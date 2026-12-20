"""Малика: созлаш саҳифаси + Telegram қўнғироқлари."""
import asyncio
import hmac
import logging
import logging.handlers
import os
import webbrowser
from pathlib import Path

import aiohttp
from aiohttp import web

from . import config
from .brain import (Brain, ClaudeCodeBrain, ScriptBrain, find_claude, load_sales,
                    pick_fastest_haiku, save_sales)
from .gapi import Gapi, GapiError
from .telegram import Telegram

log = logging.getLogger("malika")
PAGE = (Path(__file__).parent / "setup.html").read_text(encoding="utf-8")


def setup_logging():
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(config.LOG_FILE, maxBytes=2_000_000, backupCount=3,
                                              encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.handlers = [fh, sh]
    for noisy in ("pyrogram", "httpx", "httpx2", "anthropic", "aiohttp.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


class Malika:
    def __init__(self):
        self.cfg = config.load()
        self.key = config.setup_key()
        self.http: aiohttp.ClientSession | None = None
        self.gapi: Gapi | None = None
        self.tg = Telegram(self)
        self.lock = asyncio.Lock()

    def brain(self, owner: str, use_sales: bool = True):
        """use_sales=False: дўстлар ва яқинлар (контактлар) учун оддий ёрдамчи."""
        if self.cfg.get("brain") == "claude_code":
            return ClaudeCodeBrain(owner, str(config.DATA / "claude-code"), use_sales)
        if not (self.cfg.get("anthropic_key") and self.cfg.get("model")):
            return ScriptBrain(owner)  # Claude калити йўқ: вақтинча тайёр жумлалар билан
        return Brain(self.cfg["anthropic_key"], self.cfg["model"], owner, use_sales)

    async def startup(self, _app):
        self.http = aiohttp.ClientSession()
        if self.cfg.get("gapi_token"):
            self.gapi = Gapi(self.cfg["gapi_token"], self.http)
        self._tg_task = asyncio.create_task(self._keep_telegram())

    async def _keep_telegram(self):
        """Сервер ёқилганда интернет кечикса ҳам, Telegram'га ўзи қайта уланади."""
        delay = 5
        while not self.tg.running:
            if self.cfg.get("tg_api_id"):
                try:
                    async with self.lock:
                        if await self.tg.try_start():
                            return
                    return  # сессия йўқ: саҳифада кириш керак
                except Exception as e:
                    log.warning("Telegram'га уланиб бўлмади, %s сониядан кейин яна: %s %s", delay, type(e).__name__, e)
                    if self.tg.client is not None and self.tg.client.is_connected:
                        try:
                            await self.tg.client.disconnect()
                        except Exception:
                            pass
            else:
                return
            await asyncio.sleep(delay)
            delay = min(delay * 2, 120)

    async def cleanup(self, _app):
        if self.http:
            await self.http.close()

    # ---------- HTTP ----------
    def _ok_key(self, req: web.Request, body: dict | None = None) -> bool:
        k = req.query.get("k") or (body or {}).get("k") or ""
        return hmac.compare_digest(k, self.key)

    async def page(self, req):
        if not self._ok_key(req):
            return web.Response(status=403, text="Ҳавола нотўғри.")
        return web.Response(text=PAGE, content_type="text/html")

    async def status(self, req):
        if not self._ok_key(req):
            return web.json_response({"error": "forbidden"}, status=403)
        balance = None
        if self.gapi:
            try:
                balance = (await self.gapi.usage()).get("available_g")
            except Exception:
                balance = None
        try:
            lines = config.LOG_FILE.read_text(encoding="utf-8").splitlines()[-25:]
        except FileNotFoundError:
            lines = []
        return web.json_response({
            "gapi": bool(self.cfg.get("gapi_token")), "balance": balance,
            "claude": bool(self.cfg.get("anthropic_key")) or self.cfg.get("brain") == "claude_code",
            "model": "Claude Code обунаси" if self.cfg.get("brain") == "claude_code" else self.cfg.get("model"),
            "tg": self.tg.running, "tg_name": self.tg.me_name,
            "tg_api": bool(self.cfg.get("tg_api_id")),
            "in_call": len(self.tg.sessions), "log": lines, "sales": bool(load_sales()),
        })

    async def sales(self, req):
        if not self._ok_key(req):
            return web.json_response({"error": "forbidden"}, status=403)
        return web.json_response({"text": load_sales()})

    async def api(self, req):
        body = await req.json()
        if not self._ok_key(req, body):
            return web.json_response({"error": "forbidden"}, status=403)
        action = req.match_info["action"]
        async with self.lock:
            try:
                return web.json_response(await self._do(action, body))
            except GapiError as e:
                msg = "Токен нотўғри." if e.status == 401 else f"Gapi хатоси: {e.code}"
                return web.json_response({"error": msg}, status=400)
            except Exception as e:
                log.warning("%s: %s", action, e)
                return web.json_response({"error": _human(e)}, status=400)

    async def _do(self, action: str, b: dict) -> dict:
        if action == "gapi":
            token = (b.get("token") or "").strip()
            g = Gapi(token, self.http)
            usage = await g.usage()
            self.cfg["gapi_token"] = token
            config.save(self.cfg)
            self.gapi = g
            log.info("Gapi токени сақланди, баланс %s g", usage.get("available_g"))
            return {"ok": True, "balance": usage.get("available_g")}
        if action == "claude":
            key = (b.get("key") or "").strip()
            model = await pick_fastest_haiku(key)
            self.cfg.update(anthropic_key=key, model=model, brain="api")
            config.save(self.cfg)
            log.info("Claude калити сақланди, модель %s", model)
            return {"ok": True, "model": model}
        if action == "claude_code":
            if not find_claude():
                raise ClaudeCodeMissing()
            b = ClaudeCodeBrain("test", str(config.DATA / "claude-code"))
            await b.check()
            self.cfg["brain"] = "claude_code"
            config.save(self.cfg)
            log.info("Claude Code обунаси орқали мия уланди")
            return {"ok": True}
        if action == "sales":
            text = (b.get("text") or "").strip()
            if len(text) > 20000:
                raise ValueError("too long")
            save_sales(text)
            log.info("Сотув скрипти сақланди (%s белги)", len(text))
            return {"ok": True}
        if action == "tg_code":
            api_id = int(str(b.get("api_id", "")).strip())
            api_hash = (b.get("api_hash") or "").strip()
            phone = (b.get("phone") or "").replace(" ", "").strip()
            self.cfg.update(tg_api_id=api_id, tg_api_hash=api_hash)
            config.save(self.cfg)
            return {"ok": True, "state": await self.tg.send_code(api_id, api_hash, phone)}
        if action == "tg_signin":
            return {"ok": True, "state": await self.tg.sign_in(b.get("code", ""))}
        if action == "tg_password":
            return {"ok": True, "state": await self.tg.check_password(b.get("password", ""))}
        raise ValueError("unknown action")


class ClaudeCodeMissing(Exception):
    pass


def _human(e: Exception) -> str:
    n = type(e).__name__
    if n == "RuntimeError" and str(e).startswith("Claude Code"):
        return (f"{e}. Claude Code'га кирганингизни текширинг: терминалда claude деб ёзиб, "
                "/login қилинг.")
    return {
        "PhoneCodeInvalid": "Код нотўғри.",
        "PhoneCodeExpired": "Код эскирди, қайта юборинг.",
        "PasswordHashInvalid": "Пароль нотўғри.",
        "PhoneNumberInvalid": "Телефон рақам нотўғри (+998... кўринишида ёзинг).",
        "ApiIdInvalid": "api_id ёки api_hash нотўғри.",
        "AuthenticationError": "Claude калити нотўғри.",
        "PermissionDeniedError": "Claude калитида рухсат йўқ.",
        "FloodWait": "Telegram кутишни сўради, бироздан кейин уриниб кўринг.",
        "ValueError": "Маълумот нотўғри тўлдирилган.",
        "ClaudeCodeMissing": "Claude Code топилмади. Аввал уни ўрнатинг (кўрсатма шу бўлимда).",
    }.get(n, f"Хато: {n}")


def _fine_timer():
    """Windows соати одатда 15.6 мс қадам билан юради: овоз 10 мс бўлакларда кетгани
    учун узилиб эшитилади. 1 мс аниқликни ёқамиз (Linux'да кераги йўқ)."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass


def main():
    setup_logging()
    _fine_timer()
    m = Malika()
    app = web.Application()
    app.on_startup.append(m.startup)
    app.on_cleanup.append(m.cleanup)
    app.router.add_get("/", m.page)
    app.router.add_get("/api/status", m.status)
    app.router.add_get("/api/sales", m.sales)
    app.router.add_post("/api/{action}", m.api)
    host = os.environ.get("MALIKA_HOST", "127.0.0.1")
    port = int(os.environ.get("MALIKA_PORT", "8080"))
    log.info("Созлаш саҳифаси ишга тушди: %s:%s (калит: data/setup_key)", host, port)
    link = f"http://127.0.0.1:{port}/?k={m.key}"
    if os.environ.get("MALIKA_OPEN") == "1":
        # Компьютерда (Windows): ҳаволани кўрсатамиз ва браузерда ўзи очамиз.
        print(f"\nSozlash sahifasi: {link}\n", flush=True)

        async def open_browser(_app):
            asyncio.get_running_loop().call_later(1.5, webbrowser.open, link)
        app.on_startup.append(open_browser)
    web.run_app(app, host=host, port=port, print=None, access_log=None)


if __name__ == "__main__":
    main()
