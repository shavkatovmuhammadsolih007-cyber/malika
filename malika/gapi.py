"""Gapi: овоздан матн (transcribe) ва матндан овоз (tts).

Ҳужжат: https://console.gapi.uz/docs/api.html, /docs/tts.html (2026-12-20 да текширилган).
"""
import io
import json
import logging
import wave

import aiohttp
import numpy as np

log = logging.getLogger("malika.gapi")

BASE = "https://console.gapi.uz"

# Тезлик ва пул учун фақат керакли нарса: матн ва тил.
TRANSCRIBE_SETTINGS = {
    "diarization": False,
    "gender": False,
    "speaker_roles": False,
    "speaker_identification": False,
    "call_outcome": False,
    "pii": False,
    "language_detection": True,
}


class GapiError(Exception):
    def __init__(self, status: int, code: str, hint: str = ""):
        super().__init__(f"{status} {code} {hint}".strip())
        self.status = status
        self.code = code
        self.hint = hint


class BalanceExhausted(GapiError):
    pass


async def _raise_for(resp: aiohttp.ClientResponse):
    if resp.status < 400:
        return
    try:
        data = await resp.json(content_type=None)
    except Exception:
        data = {}
    code = (data or {}).get("error", "error")
    hint = (data or {}).get("hint", "")
    if resp.status == 429 and code == "insufficient_balance":
        raise BalanceExhausted(resp.status, code, hint)
    raise GapiError(resp.status, code, hint)


def pcm_to_wav(pcm: bytes, rate: int, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def downsample_48k_to_16k(pcm: bytes) -> bytes:
    """48 кГц моно -> 16 кГц моно (3 тадан ўртача: оддий паст ўтказувчи фильтр)."""
    a = np.frombuffer(pcm, dtype=np.int16)
    n = len(a) - len(a) % 3
    if n <= 0:
        return b""
    b = a[:n].astype(np.int32).reshape(-1, 3).mean(axis=1)
    return np.clip(b, -32768, 32767).astype(np.int16).tobytes()


def wav_to_pcm_mono(data: bytes, want_rate: int) -> bytes:
    with wave.open(io.BytesIO(data), "rb") as w:
        ch, sw, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
        frames = w.readframes(w.getnframes())
    if sw != 2:
        raise ValueError(f"wav sample width {sw}")
    a = np.frombuffer(frames, dtype=np.int16)
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1).astype(np.int16)
    if rate != want_rate:
        # Gapi'дан тўғри частота сўраймиз, бу эса фақат эҳтиёт учун.
        x_old = np.linspace(0, 1, num=len(a), endpoint=False)
        x_new = np.linspace(0, 1, num=int(len(a) * want_rate / rate), endpoint=False)
        a = np.interp(x_new, x_old, a.astype(np.float32)).astype(np.int16)
    return a.tobytes()


class Gapi:
    def __init__(self, token: str, session: aiohttp.ClientSession):
        self.token = token
        self.http = session

    @property
    def _auth(self):
        return {"Authorization": f"Bearer {self.token}"}

    async def usage(self) -> dict:
        """Бепул текшириш: available_g, balance_g. Нотўғри токен -> 401 invalid_token."""
        async with self.http.get(f"{BASE}/v1/usage", headers=self._auth,
                                 timeout=aiohttp.ClientTimeout(total=20)) as r:
            await _raise_for(r)
            return await r.json(content_type=None)

    async def transcribe(self, pcm16k: bytes) -> tuple[str, str | None]:
        """16 кГц моно PCM -> (матн лотинда, тил коди ёки None)."""
        form = aiohttp.FormData()
        form.add_field("file", pcm_to_wav(pcm16k, 16000), filename="utt.wav",
                       content_type="audio/wav")
        form.add_field("settings", json.dumps(TRANSCRIBE_SETTINGS))
        async with self.http.post(f"{BASE}/v1/transcribe", headers=self._auth, data=form,
                                  timeout=aiohttp.ClientTimeout(total=200)) as r:
            await _raise_for(r)
            job_id = r.headers.get("X-Job-Id")
            if r.status == 202:
                # Қисқа гап учун бўлмаслиги керак; кутмаймиз.
                log.warning("transcribe 202 (кечикди), job=%s", job_id)
                return "", None
            data = await r.json(content_type=None)
        if job_id:
            await self._delete_audio(job_id)
        text = (data.get("text") or "").strip()
        lang = (data.get("language") or {}).get("code")
        return text, lang

    async def _delete_audio(self, job_id: str):
        try:
            async with self.http.delete(f"{BASE}/v1/jobs/{job_id}/audio", headers=self._auth,
                                        timeout=aiohttp.ClientTimeout(total=20)) as r:
                if r.status >= 400:
                    log.warning("аудиони ўчириб бўлмади job=%s status=%s", job_id, r.status)
        except Exception as e:  # тармоқ хатоси қўнғироқни бузмасин
            log.warning("аудиони ўчириш хатоси job=%s: %s", job_id, e)

    async def tts_cached(self, text: str, sample_rate: int = 48000) -> bytes:
        """Доимий гаплар (салом, «qaytarib ayting») учун: бир марта овоз қилиб,
        дискда сақлаймиз — кейинги қўнғироқларда дарҳол янграйди."""
        import hashlib
        from .config import DATA
        d = DATA / "tts_cache"
        d.mkdir(exist_ok=True)
        f = d / (hashlib.sha256(f"{sample_rate}|{text}".encode()).hexdigest()[:24] + ".pcm")
        if f.exists():
            return f.read_bytes()
        pcm = await self.tts(text, sample_rate)
        f.write_bytes(pcm)
        return pcm

    async def tts(self, text: str, sample_rate: int = 48000) -> bytes:
        """Матн -> моно 16-бит PCM (sample_rate частотада). Овоз: malika."""
        body = {
            "text": text[:4000],
            "voice": "malika",
            "role": "assistant",
            "style": "calm",
            "format": "wav",
            "sample_rate": sample_rate,
        }
        async with self.http.post(f"{BASE}/v1/tts", headers=self._auth, json=body,
                                  timeout=aiohttp.ClientTimeout(total=150)) as r:
            await _raise_for(r)
            if r.status == 202:
                data = await r.json(content_type=None)
                return await self._tts_wait(data.get("result_url") or f"{BASE}/v1/tts/{data['id']}",
                                            sample_rate)
            raw = await r.read()
        return wav_to_pcm_mono(raw, sample_rate)

    async def _tts_wait(self, url: str, sample_rate: int) -> bytes:
        import asyncio
        for _ in range(60):
            await asyncio.sleep(1)
            async with self.http.get(url, headers=self._auth) as r:
                await _raise_for(r)
                if r.content_type.startswith("audio/"):
                    return wav_to_pcm_mono(await r.read(), sample_rate)
        raise GapiError(504, "tts_timeout")
