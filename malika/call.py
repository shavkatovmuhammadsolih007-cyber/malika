"""Битта қўнғироқ: эшитиш (VAD) -> Gapi матн -> Claude -> Gapi овоз -> Telegram."""
import asyncio
import io
import logging
import time
import wave
from collections import deque

import numpy as np
import webrtcvad

from .gapi import BalanceEmpty, Gapi, GapiError

log = logging.getLogger("malika.call")

RATE = 48000                     # py-tgcalls AudioQuality.HIGH
CHANNELS = 2
FRAME_MS = 10
FRAME_BYTES = RATE * 2 * CHANNELS * FRAME_MS // 1000   # 1920 байт = 10 мс стерео
VAD_MS = 20
VAD_SAMPLES = RATE * VAD_MS // 1000                     # 960 намуна (моно)

START_FRAMES = 4        # 4×20 мс овоз бўлса — гап бошланди
END_SILENCE_MS = 700    # 0.7 с жимлик — гап тугади
PREROLL_MS = 300
MIN_SPEECH_MS = 400
MAX_SPEECH_S = 60
BARGE_IN_MS = 300       # Малика гапираётганда одам 0.3 с гапирса — Малика тўхтайди


def pcm_to_wav(pcm_mono16k: bytes, rate: int = 16000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm_mono16k)
    return out.getvalue()


def wav_to_call_pcm(data: bytes) -> bytes:
    """Ҳар қандай WAV -> 48 кГц стерео s16le (Telegram учун)."""
    with wave.open(io.BytesIO(data), "rb") as w:
        ch, sw, sr = w.getnchannels(), w.getsampwidth(), w.getframerate()
        raw = w.readframes(w.getnframes())
    if sw != 2:
        raise ValueError(f"WAV {sw * 8}-бит, 16-бит кутилган")
    a = np.frombuffer(raw, dtype=np.int16).reshape(-1, ch).astype(np.float32)
    mono = a.mean(axis=1)
    if sr != RATE and len(mono):
        n = int(len(mono) * RATE / sr)
        mono = np.interp(np.linspace(0, len(mono) - 1, n), np.arange(len(mono)), mono)
    m = np.clip(mono, -32768, 32767).astype(np.int16)
    return np.repeat(m[:, None], CHANNELS, axis=1).tobytes()


class Player:
    """Овозни 10 мс бўлакларда, вақтга мос юборади."""

    def __init__(self, send):
        self._send = send
        self._buf = bytearray()
        self._task: asyncio.Task | None = None
        self.idle = asyncio.Event()
        self.idle.set()

    def start(self):
        self._task = asyncio.create_task(self._run())

    def add(self, pcm: bytes):
        self._buf += pcm
        self.idle.clear()

    def clear(self):
        self._buf.clear()
        self.idle.set()

    @property
    def speaking(self) -> bool:
        return len(self._buf) > 0

    async def _run(self):
        silence = bytes(FRAME_BYTES)
        nxt = time.monotonic()
        while True:
            if self._buf:
                chunk = bytes(self._buf[:FRAME_BYTES]).ljust(FRAME_BYTES, b"\0")
                del self._buf[:FRAME_BYTES]
                if not self._buf:
                    self.idle.set()
            else:
                chunk = silence
            try:
                await self._send(chunk)
            except Exception as e:
                log.debug("send_frame: %s", e)
            nxt += FRAME_MS / 1000
            delay = nxt - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            elif delay < -0.2:          # жуда орқада қолсак — қайта бошлаймиз
                nxt = time.monotonic()

    def stop(self):
        if self._task:
            self._task.cancel()


class CallSession:
    def __init__(self, chat_id: int, caller: str, gapi: Gapi, brain, send_frame,
                 greeting_pcm: bytes | None, on_fatal):
        self.chat_id = chat_id
        self.caller = caller
        self.gapi = gapi
        self.brain = brain
        self.on_fatal = on_fatal
        self.vad = webrtcvad.Vad(2)
        self.player = Player(send_frame)
        self.greeting_pcm = greeting_pcm
        self.history: list[dict] = []
        self.transcript: list[str] = []
        self._mono = bytearray()
        self._pre = deque(maxlen=PREROLL_MS // VAD_MS)
        self._speech = bytearray()
        self._voiced_run = 0
        self._silence_ms = 0
        self._in_speech = False
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()
        self._reply_task: asyncio.Task | None = None
        self._worker: asyncio.Task | None = None
        self.closed = False
        self.lang = "uz"
        self.ru_voice_ok = True

    def start(self):
        self.player.start()
        if self.greeting_pcm:
            self.player.add(self.greeting_pcm)
        self._worker = asyncio.create_task(self._work())

    # --- эшитиш ---------------------------------------------------------------
    def feed(self, pcm_stereo: bytes):
        """py-tgcalls'дан келган кирувчи овоз (48 кГц стерео s16le)."""
        if self.closed or not pcm_stereo:
            return
        a = np.frombuffer(pcm_stereo, dtype=np.int16)
        if len(a) % CHANNELS == 0:
            a = a.reshape(-1, CHANNELS).mean(axis=1).astype(np.int16)
        self._mono += a.tobytes()
        step = VAD_SAMPLES * 2
        while len(self._mono) >= step:
            frame = bytes(self._mono[:step])
            del self._mono[:step]
            self._on_vad_frame(frame)

    def _on_vad_frame(self, frame: bytes):
        voiced = self.vad.is_speech(frame, RATE)
        if not self._in_speech:
            self._pre.append(frame)
            self._voiced_run = self._voiced_run + 1 if voiced else 0
            if self._voiced_run >= START_FRAMES:
                self._in_speech = True
                self._speech = bytearray(b"".join(self._pre))
                self._pre.clear()
                self._silence_ms = 0
            return
        self._speech += frame
        if voiced:
            self._silence_ms = 0
            heard_ms = len(self._speech) // 2 * 1000 // RATE
            if self.player.speaking and heard_ms >= BARGE_IN_MS:
                self._interrupt()
        else:
            self._silence_ms += VAD_MS
        too_long = len(self._speech) >= RATE * 2 * MAX_SPEECH_S
        if self._silence_ms >= END_SILENCE_MS or too_long:
            self._in_speech = False
            self._voiced_run = 0
            speech_ms = len(self._speech) // 2 * 1000 // RATE - self._silence_ms
            if speech_ms >= MIN_SPEECH_MS:
                tail = (self._silence_ms - 200) * RATE // 1000 * 2   # охирги жимликни кесамиз
                self._queue.put_nowait(bytes(self._speech[:len(self._speech) - max(tail, 0)]))
            self._speech = bytearray()

    def _interrupt(self):
        """Одам Малика гапини бўлди: Малика жим бўлади ва тинглайди."""
        self.player.clear()
        if self._reply_task and not self._reply_task.done():
            self._reply_task.cancel()

    # --- ўйлаш ва гапириш ------------------------------------------------------
    async def _work(self):
        while not self.closed:
            speech = await self._queue.get()
            try:
                mono = np.frombuffer(speech, dtype=np.int16)
                n = len(mono) // 3 * 3
                mono16k = mono[:n].reshape(-1, 3).mean(axis=1).astype(np.int16)
                t0 = time.monotonic()
                text, lang = await self.gapi.transcribe(pcm_to_wav(mono16k.tobytes()))
                log.info("Эшитдим (%.1f с, %s): %s", time.monotonic() - t0, lang, text)
                if not text:
                    continue
                if lang in ("uz", "ru"):
                    self.lang = lang if (lang == "uz" or self.ru_voice_ok) else "uz"
                self.transcript.append(f"{self.caller}: {text}")
                if self.history and self.history[-1]["role"] == "user":
                    self.history[-1]["content"] += " " + text
                else:
                    self.history.append({"role": "user", "content": text})
                self._reply_task = asyncio.create_task(self._reply())
                try:
                    await self._reply_task
                except asyncio.CancelledError:
                    if self.closed:
                        raise
            except BalanceEmpty:
                log.error("Gapi баланси тугади")
                await self.on_fatal(self.chat_id)
                return
            except GapiError as e:
                log.error("Gapi хатоси: %s", e)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Жавоб беришда хато")

    async def _reply(self):
        said = []
        try:
            for _attempt in range(2):
                try:
                    await self._speak(said)
                    return
                except GapiError as e:
                    if self.lang != "ru" or e.status != 400 or said:
                        raise
                    # Gapi русча матнни ўқимаса — шу жавобни ўзбекча қайта айтамиз
                    log.warning("Русча овоз бўлмади (%s), ўзбекчага ўтдим", e.code)
                    self.ru_voice_ok = False
                    self.lang = "uz"
        finally:
            if said:
                text = " ".join(said)
                self.history.append({"role": "assistant", "content": text})
                self.transcript.append(f"Малика: {text}")

    async def _speak(self, said: list):
        async for sent in self.brain.reply_sentences(self.history, self.lang):
            t0 = time.monotonic()
            wav = await self.gapi.tts(sent, RATE)
            log.info("Малика (%.1f с): %s", time.monotonic() - t0, sent)
            self.player.add(wav_to_call_pcm(wav))
            said.append(sent)

    async def close(self):
        self.closed = True
        self.player.stop()
        for t in (self._reply_task, self._worker):
            if t and not t.done():
                t.cancel()
