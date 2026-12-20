"""Битта қўнғироқ: эшитиш (VAD) -> Gapi матн -> Claude -> Gapi malika овози -> Telegram."""
import asyncio
import collections
import logging
import time

import webrtcvad

from .brain import END_TAG, Brain
from .gapi import BalanceExhausted, Gapi, downsample_48k_to_16k

log = logging.getLogger("malika.call")

RATE = 48000
FRAME_MS = 10
FRAME_BYTES = RATE * 2 * FRAME_MS // 1000  # 960 байт: 10 мс, 48 кГц, моно, 16 бит

START_VOICED_MS = 120      # шунча овоз бўлса — гап бошланди
END_SILENCE_MS = 900       # шунча жимлик бўлса — гап тугади (одам гапини охиригача айтсин)
MIN_UTTER_MS = 350         # бундан қисқа шовқинни ташлаймиз
MAX_UTTER_MS = 25000
PREROLL_MS = 250
BARGE_IN_MS = 2500         # Малика гапираётганда одам шунча гапирса — тўхтайди
                           # («Алло» каби қисқа сўз Маликани тўхтатмайди)
MAX_CALL_SECONDS = 10 * 60
FALLBACK = "Kechirasiz, yaxshi eshitmadim. Qaytarib ayta olasizmi?"


class CallSession:
    def __init__(self, chat_id: int, caller: str, gapi: Gapi, brain: Brain, send_pcm, hangup,
                 on_done):
        self.chat_id = chat_id
        self.caller = caller
        self.gapi = gapi
        self.brain = brain
        self._send_pcm = send_pcm      # async (bytes 960) -> None
        self._hangup = hangup          # async () -> None
        self._on_done = on_done        # async (CallSession) -> None
        self.vad = webrtcvad.Vad(2)
        self.messages: list[dict] = []
        self.transcript: list[str] = []
        self.started = time.monotonic()
        self.closed = False

        self._rest = b""
        self._preroll = collections.deque(maxlen=PREROLL_MS // FRAME_MS)
        self._in_speech = False
        self._voiced_run = 0
        self._silence_ms = 0
        self._speech_ms = 0
        self._utter = bytearray()

        self._play_q: asyncio.Queue = asyncio.Queue()
        self._speaking = False
        self._turn_task: asyncio.Task | None = None
        self._utter_q: asyncio.Queue = asyncio.Queue()
        self._tasks: list[asyncio.Task] = []
        self._hangup_after_play = False
        self._t0 = time.monotonic()
        self._turn_pcm = b""
        self._snap = (0, 0)

    # ---------- ишга тушириш / тўхтатиш ----------
    def start(self):
        self._tasks = [asyncio.create_task(self._player()),
                       asyncio.create_task(self._turns()),
                       asyncio.create_task(self._watchdog())]
        self._turn_task = asyncio.create_task(self._say_text(self.brain.greeting(), cached=True))
        self.messages.append({"role": "user", "content": "(qo'ng'iroq boshlandi)"})
        self.messages.append({"role": "assistant", "content": self.brain.greeting()})
        self.transcript.append(f"Malika: {self.brain.greeting()}")

    async def close(self, reason: str):
        if self.closed:
            return
        self.closed = True
        log.info("Қўнғироқ тугади (%s), chat=%s", reason, self.chat_id)
        me = asyncio.current_task()
        for t in self._tasks + ([self._turn_task] if self._turn_task else []):
            if t is not me:
                t.cancel()
        try:
            await self._on_done(self)
        except Exception:
            log.exception("on_done хатоси")

    # ---------- кирувчи овоз ----------
    def feed(self, pcm: bytes):
        if self.closed:
            return
        data = self._rest + pcm
        n = len(data) - len(data) % FRAME_BYTES
        self._rest = data[n:]
        for i in range(0, n, FRAME_BYTES):
            self._frame(data[i:i + FRAME_BYTES])

    def _frame(self, f: bytes):
        try:
            voiced = self.vad.is_speech(f, RATE)
        except Exception:
            voiced = False
        if not self._in_speech:
            self._preroll.append(f)
            self._voiced_run = self._voiced_run + FRAME_MS if voiced else 0
            if self._voiced_run >= START_VOICED_MS:
                self._in_speech = True
                self._utter = bytearray(b"".join(self._preroll))
                self._speech_ms = self._voiced_run
                self._silence_ms = 0
            return
        self._utter += f
        if voiced:
            self._speech_ms += FRAME_MS
            self._silence_ms = 0
            if self._speaking and self._speech_ms >= BARGE_IN_MS:
                self._interrupt()
        else:
            self._silence_ms += FRAME_MS
        total_ms = len(self._utter) // FRAME_BYTES * FRAME_MS
        if self._silence_ms >= END_SILENCE_MS or total_ms >= MAX_UTTER_MS:
            self._in_speech = False
            self._voiced_run = 0
            self._preroll.clear()
            if self._speech_ms >= MIN_UTTER_MS:
                self._utter_q.put_nowait(bytes(self._utter))
            self._utter = bytearray()

    def _interrupt(self):
        """Одам Маликанинг гапини бўлди: овозни ва жорий жавобни тўхтатамиз."""
        if self._turn_task and not self._turn_task.done():
            self._turn_task.cancel()
        while not self._play_q.empty():
            self._play_q.get_nowait()
        self._speaking = False
        log.info("Одам гапни бўлди")

    # ---------- навбатлар ----------
    async def _turns(self):
        while True:
            pcm = await self._utter_q.get()
            busy = self._turn_task and not self._turn_task.done()
            if busy and not self._speaking:
                # Малика ҳали гапирмаган: одам гапини давом эттиряпти. Жорий жавобни
                # бекор қилиб, олдинги ва янги гапни битта гап деб қайта эшитамиз.
                self._turn_task.cancel()
                try:
                    await self._turn_task
                except BaseException:
                    pass
                del self.messages[self._snap[0]:]
                del self.transcript[self._snap[1]:]
                pcm = self._turn_pcm + pcm
            elif busy:
                # Малика гапиряпти: гапини охиригача айтсин, кейин жавоб беради.
                try:
                    await self._turn_task
                except BaseException:
                    pass
            while not self._utter_q.empty():
                pcm += self._utter_q.get_nowait()
            self._turn_pcm = pcm
            self._snap = (len(self.messages), len(self.transcript))
            self._turn_task = asyncio.create_task(self._turn(pcm))

    async def _turn(self, pcm48: bytes):
        self._t0 = time.monotonic()
        try:
            # shield: гап бекор қилинса ҳам, Gapi'даги аудио барибир ўчирилади.
            text, lang = await asyncio.shield(
                asyncio.ensure_future(self.gapi.transcribe(downsample_48k_to_16k(pcm48))))
        except BalanceExhausted:
            log.error("Gapi баланси тугади")
            await self._end_call("gapi_balance")
            return
        except Exception as e:
            log.warning("transcribe хатоси: %s", e)
            return
        if not text:
            return
        log.info("Одам (%s): %s  [матнга %.1f с]", lang, text, time.monotonic() - self._t0)
        self.transcript.append(f"{self.caller}: {text}")
        self.messages.append({"role": "user", "content": text})
        await self._reply()

    async def _reply(self):
        said: list[str] = []
        end = False
        tts_jobs: asyncio.Queue = asyncio.Queue()
        tts_tasks: list[asyncio.Task] = []
        failed = False

        async def speaker():
            while True:
                job = await tts_jobs.get()
                if job is None:
                    return
                sentence, fut = job
                waited = time.monotonic()
                pcm = await fut
                if said and self._play_q.empty():
                    log.info("Гаплар орасида тўхталиш: кейинги гап овози %.1f с кечикди",
                             time.monotonic() - waited)
                if not said:
                    log.info("Малика жавоб бера бошлади: одам гапи тугагандан %.1f с кейин",
                             time.monotonic() - self._t0 + END_SILENCE_MS / 1000)
                self._speaking = True
                await self._enqueue(pcm)
                said.append(sentence)

        sp = asyncio.create_task(speaker())
        try:
            async for s in self.brain.sentences(self.messages):
                if END_TAG in s:
                    end = True
                    s = s.replace(END_TAG, "").strip()
                if not s:
                    continue
                # Ҳар гапни алоҳида овоз қиламиз; кейингиси олдинроқ тайёрланади.
                t = asyncio.create_task(self.gapi.tts(s, RATE))
                tts_tasks.append(t)
                tts_jobs.put_nowait((s, t))
            tts_jobs.put_nowait(None)
            await sp
            await self._play_q.join()
        except BalanceExhausted:
            log.error("Gapi баланси тугади")
            await self._end_call("gapi_balance")
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            failed = True
            log.exception("жавоб хатоси")
        finally:
            # Гап бўлинса ёки хато бўлса, ортиқча овоз қилишга пул сарфламаймиз.
            sp.cancel()
            for t in tts_tasks:
                if not t.done():
                    t.cancel()
                elif not t.cancelled():
                    t.exception()  # хатоси ўқилди: «never retrieved» огоҳлантириши бўлмайди
            if said:
                reply = " ".join(said)
                log.info("Малика: %s", reply)
                self.messages.append({"role": "assistant", "content": reply})
                self.transcript.append(f"Malika: {reply}")
            elif self.messages and self.messages[-1]["role"] == "user":
                self.messages.append({"role": "assistant", "content": "..."})
            self._speaking = False
        if failed and not said:
            await self._say_text(FALLBACK, cached=True)
            self.messages[-1] = {"role": "assistant", "content": FALLBACK}
            self.transcript.append(f"Malika: {FALLBACK}")
        if end:
            await self._end_call("xayr")

    async def _say_text(self, text: str, cached: bool = False):
        try:
            tts = getattr(self.gapi, "tts_cached", None) if cached else None
            pcm = await (tts or self.gapi.tts)(text, RATE)
        except BalanceExhausted:
            log.error("Gapi баланси тугади")
            await self._end_call("gapi_balance")
            return
        except Exception as e:
            log.warning("tts хатоси: %s", e)
            return
        log.info("Малика: %s", text)
        self._speaking = True
        await self._enqueue(pcm)
        await self._play_q.join()
        self._speaking = False

    async def _enqueue(self, pcm: bytes):
        for i in range(0, len(pcm), FRAME_BYTES):
            chunk = pcm[i:i + FRAME_BYTES]
            if len(chunk) < FRAME_BYTES:
                chunk += b"\x00" * (FRAME_BYTES - len(chunk))
            self._play_q.put_nowait(chunk)

    async def _player(self):
        """Овозни реал вақт тезлигида юборади: ҳар 10 мс га битта кадр.
        Соат кечикса (Windows'да уйғониш 15 мс гача), орқада қолган кадрларни дарҳол
        юбориб қувиб етамиз — овоз секинлашмайди ва узилмайди."""
        LEAD = 0.03  # 30 мс олдиндан юбориб турамиз (кичик захира)
        next_t = time.monotonic()
        while True:
            if self._play_q.empty():
                chunk = await self._play_q.get()
                next_t = max(next_t, time.monotonic())   # жимликдан кейин — янгидан
            else:
                chunk = self._play_q.get_nowait()
            try:
                await self._send_pcm(chunk)
            except Exception as e:
                log.debug("send_frame: %s", e)
            finally:
                self._play_q.task_done()
            next_t += FRAME_MS / 1000
            delay = next_t - LEAD - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)

    async def _watchdog(self):
        while True:
            await asyncio.sleep(5)
            if time.monotonic() - self.started > MAX_CALL_SECONDS:
                log.info("Қўнғироқ вақти тугади (%s сония)", MAX_CALL_SECONDS)
                await self._end_call("timeout")
                return

    async def _end_call(self, reason: str):
        try:
            await self._hangup()
        except Exception as e:
            log.debug("hangup: %s", e)
        await self.close(reason)
