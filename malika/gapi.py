"""Gapi: овоздан матн (/v1/transcribe) ва матндан овоз (/v1/tts)."""
import asyncio
import json
import logging

import httpx

log = logging.getLogger("malika.gapi")

BASE = "https://console.gapi.uz"

STT_SETTINGS = {
    "diarization": False,
    "gender": False,
    "speaker_roles": False,
    "speaker_identification": False,
    "call_outcome": False,
    "pii": False,
    "language_detection": True,
    # Ҳужжатга кўра янги лойиҳада булар ҳам ёқилган ва қимматроқ (×1.2, ×1.3):
    "voice_events": False,
    "summary": False,
}


class GapiError(Exception):
    def __init__(self, status: int, code: str, text: str = ""):
        super().__init__(f"{status} {code} {text}".strip())
        self.status = status
        self.code = code


class BalanceEmpty(GapiError):
    pass


def _raise(r: httpx.Response):
    if r.status_code < 400:
        return
    code = ""
    try:
        body = r.json()
        code = body.get("error") or body.get("code") or body.get("detail") or ""
        if isinstance(code, dict):
            code = code.get("code", "")
    except Exception:
        body = r.text[:300]
    if r.status_code == 429 and "insufficient_balance" in (str(code) + r.text):
        log.error("Gapi баланси тугади")
        raise BalanceEmpty(r.status_code, "insufficient_balance")
    raise GapiError(r.status_code, str(code), r.text[:300])


class Gapi:
    def __init__(self, token: str):
        self.http = httpx.AsyncClient(
            base_url=BASE,
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(60, connect=10),
        )

    async def close(self):
        await self.http.aclose()

    async def usage(self) -> dict:
        """Бепул: токенни ва балансни текшириш."""
        r = await self.http.get("/v1/usage")
        _raise(r)
        return r.json()

    async def transcribe(self, wav: bytes) -> tuple[str, str | None]:
        """Қайтаради: (матн, тил коди ёки None)."""
        r = await self.http.post(
            "/v1/transcribe",
            files={"file": ("speech.wav", wav, "audio/wav")},
            data={"settings": json.dumps(STT_SETTINGS)},
        )
        _raise(r)
        body = r.json()
        job_id = r.headers.get("X-Job-Id")
        if job_id:
            try:
                d = await self.http.delete(f"/v1/jobs/{job_id}/audio")
                if d.status_code >= 400:
                    log.warning("Аудиони ўчириб бўлмади: %s", d.status_code)
            except Exception as e:  # аудиони ўчириш суҳбатни тўхтатмасин
                log.warning("Аудиони ўчириб бўлмади: %s", e)
        text = (body.get("text") or "").strip()
        lang = (body.get("language") or {}).get("code")
        return text, lang

    async def tts(self, text: str, sample_rate: int = 48000) -> bytes:
        """Малика овозида WAV қайтаради."""
        r = await self.http.post(
            "/v1/tts",
            json={
                "text": text[:4000],
                "voice": "malika",
                "role": "assistant",
                "style": "calm",
                "format": "wav",
                "sample_rate": sample_rate,
            },
        )
        _raise(r)
        if r.status_code == 202:            # 2 дақиқадан ошса: тайёр бўлгунча кутамиз
            url = r.json().get("result_url")
            for _ in range(60):
                await asyncio.sleep(1)
                g = await self.http.get(url)
                _raise(g)
                if g.headers.get("content-type", "").startswith("audio/"):
                    return g.content
            raise GapiError(504, "tts_timeout")
        return r.content
