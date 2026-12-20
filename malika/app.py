"""Малика: созлаш саҳифаси + Telegram қўнғироқ боти."""
import asyncio
import collections
import hashlib
import json
import logging
import os
import secrets
import sys
from pathlib import Path

from aiohttp import web
from telethon import TelegramClient
from telethon.errors import (PasswordHashInvalidError, PhoneCodeExpiredError,
                             PhoneCodeInvalidError, PhoneNumberInvalidError,
                             SessionPasswordNeededError, FloodWaitError)

from .brain import Brain, pick_haiku
from .gapi import BalanceEmpty, Gapi, GapiError
from .call import RATE, CHANNELS, CallSession, wav_to_call_pcm

DATA = Path(os.environ.get("MALIKA_DATA", Path(__file__).resolve().parent.parent / "data"))
DATA.mkdir(parents=True, exist_ok=True)
CONFIG = DATA / "config.json"
PAGE = Path(__file__).with_name("setup.html")

# --- лог: файлга ва саҳифага ---------------------------------------------------
RECENT = collections.deque(maxlen=60)


class _Ring(logging.Handler):
    def emit(self, record):
        RECENT.append(self.format(record))


fmt = logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S")
root = logging.getLogger()
root.setLevel(logging.INFO)
for h in (logging.StreamHandler(sys.stdout), logging.FileHandler(DATA / "malika.log", encoding="utf-8"), _Ring()):
    h.setFormatter(fmt)
    root.addHandler(h)
logging.getLogger("telethon").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
log = logging.getLogger("malika")


def load_cfg() -> dict:
    return json.loads(CONFIG.read_text()) if CONFIG.exists() else {}


def save_cfg(cfg: dict):
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(CONFIG)


def secret_key() -> str:
    p = DATA / "secret"
    if not p.exists():
        p.write_text(secrets.token_urlsafe(18))
        os.chmod(p, 0o600)
    return p.read_text().strip()


GREETING = ("Assalomu alaykum! Men Malika, {owner}ning yordamchisiman. "
            "{owner} hozir telefonni ololmaydi. Sizga qanday yordam bera olaman? "
            "Ruscha gapirsangiz ham bo'ladi.")


class Malika:
    def __init__(self):
        self.cfg = load_cfg()
        self.tg: TelegramClient | None = None
        self.phone_hash: str | None = None
        self.calls = None
        self.running = False
        self.sessions: dict[int, CallSession] = {}
        self.gapi: Gapi | None = None
        self.brain: Brain | None = None
        self.greeting_pcm: bytes | None = None

    # --- Telegram'га кириш -----------------------------------------------------
    async def tg_client(self) -> TelegramClient:
        if self.tg is None:
            self.tg = TelegramClient(str(DATA / "malika"), int(self.cfg["api_id"]),
                                     self.cfg["api_hash"], device_model="Malika",
                                     system_version="server", app_version="1.0")
        if not self.tg.is_connected():
            await self.tg.connect()
        return self.tg

    async def tg_authorized(self) -> bool:
        if not self.cfg.get("api_id"):
            return False
        try:
            return await (await self.tg_client()).is_user_authorized()
        except Exception as e:
            log.warning("Telegram'га уланиб бўлмади: %s", e)
            return False

    # --- ботни ишга тушириш ----------------------------------------------------
    async def start_bot(self):
        if self.running:
            return
        from pytgcalls import PyTgCalls
        from pytgcalls import filters as fl
        from pytgcalls.types import ChatUpdate, Device, Direction, StreamFrames

        c = self.cfg
        self.gapi = Gapi(c["gapi_token"])
        self.brain = Brain(c["anthropic_key"], c["model"], c.get("owner", ""), c.get("extra", ""))
        await self._load_greeting()

        self.calls = PyTgCalls(await self.tg_client())

        @self.calls.on_update(fl.chat_update(ChatUpdate.Status.INCOMING_CALL))
        async def _incoming(_, u: ChatUpdate):
            await self.on_incoming(u.chat_id)

        @self.calls.on_update(fl.stream_frame(Direction.INCOMING, Device.MICROPHONE | Device.SPEAKER))
        async def _frames(_, u: StreamFrames):
            s = self.sessions.get(u.chat_id)
            if s:
                s.feed(b"".join(f.frame for f in u.frames))

        @self.calls.on_update(fl.chat_update(ChatUpdate.Status.LEFT_CALL))
        async def _ended(_, u: ChatUpdate):
            await self.on_ended(u.chat_id)

        await self.calls.start()
        self.running = True
        me = await self.tg.get_me()
        log.info("Малика ишга тушди. Telegram: %s. Қўнғироқ кутяпман.", me.first_name)

    async def greeting_file(self, gapi: Gapi) -> Path:
        """Салом овози: бир марта яратилади, кейин файлдан олинади (пул кетмайди)."""
        text = GREETING.format(owner=self.cfg.get("owner") or "xo'jayinim")
        f = DATA / f"greeting_{hashlib.sha1(text.encode()).hexdigest()[:10]}.wav"
        if not f.exists():
            f.write_bytes(await gapi.tts(text, RATE))
        return f

    async def _load_greeting(self):
        try:
            f = await self.greeting_file(self.gapi)
            self.greeting_pcm = wav_to_call_pcm(f.read_bytes())
        except GapiError as e:
            log.warning("Саломни овоз қилиб бўлмади: %s", e)
            self.greeting_pcm = None

    async def on_incoming(self, chat_id: int):
        from pytgcalls.types import ExternalMedia, MediaStream, RecordStream
        from pytgcalls.types.raw import AudioParameters

        try:
            who = await self.tg.get_entity(chat_id)
            caller = " ".join(x for x in (who.first_name, who.last_name) if x) or str(chat_id)
        except Exception:
            caller = str(chat_id)
        log.info("Қўнғироқ: %s", caller)
        if self.sessions:
            log.info("Бошқа суҳбат кетяпти, бу қўнғироқ олинмади")
            return
        try:
            u = await self.gapi.usage()
            if float(u.get("available_g", 1)) <= 0:
                log.error("Gapi баланси тугади")
                return
        except BalanceEmpty:
            return
        except Exception as e:
            log.warning("Балансни текшириб бўлмади: %s", e)

        params = AudioParameters(bitrate=RATE, channels=CHANNELS)

        async def send(chunk: bytes):
            from pytgcalls.types import Device
            await self.calls.send_frame(chat_id, Device.MICROPHONE, chunk)

        s = CallSession(chat_id, caller, self.gapi, self.brain, send,
                        self.greeting_pcm, self.hang_up)
        self.sessions[chat_id] = s
        try:
            await self.calls.play(chat_id, MediaStream(ExternalMedia.AUDIO, params))
            await self.calls.record(chat_id, RecordStream(True, params))
        except Exception:
            log.exception("Қўнғироқни олиб бўлмади")
            self.sessions.pop(chat_id, None)
            return
        s.start()
        log.info("Қўнғироқ олинди")

    async def hang_up(self, chat_id: int):
        try:
            await self.calls.leave_call(chat_id)
        except Exception:
            pass
        await self.on_ended(chat_id)

    async def on_ended(self, chat_id: int):
        s = self.sessions.pop(chat_id, None)
        if not s:
            return
        await s.close()
        log.info("Қўнғироқ тугади: %s", s.caller)
        if not s.transcript:
            return
        try:
            summ = await self.brain.summary(s.history)
        except Exception as e:
            log.warning("Хулоса ёзиб бўлмади: %s", e)
            summ = ""
        msg = f"📞 Малика: {s.caller} қўнғироқ қилди.\n\n{summ}\n\n— Суҳбат —\n" + "\n".join(s.transcript)
        try:
            await self.tg.send_message("me", msg[:4000])
        except Exception as e:
            log.warning("Хулосани Telegram'га юбориб бўлмади: %s", e)


M = Malika()
KEY = secret_key()


# --- веб-саҳифа ----------------------------------------------------------------
@web.middleware
async def guard(request, handler):
    if request.path.startswith("/api/") and not secrets.compare_digest(
            request.headers.get("X-Key", ""), KEY):
        return web.json_response({"error": "Ҳавола нотўғри"}, status=403)
    return await handler(request)


def err(text, status=400):
    return web.json_response({"ok": False, "error": text}, status=status)


async def index(_):
    return web.FileResponse(PAGE, headers={"Cache-Control": "no-store"})


async def status(_):
    c = M.cfg
    out = {"keys": bool(c.get("gapi_token") and c.get("anthropic_key")),
           "tg_app": bool(c.get("api_id")), "owner": c.get("owner", ""),
           "model": c.get("model"), "running": M.running,
           "telegram": False, "balance": None, "log": list(RECENT)[-25:]}
    if out["tg_app"]:
        out["telegram"] = await M.tg_authorized()
    if M.gapi:
        try:
            u = await M.gapi.usage()
            out["balance"] = u.get("available_g")
        except Exception:
            pass
    return web.json_response(out)


async def save_keys(request):
    b = await request.json()
    gapi_token = (b.get("gapi_token") or "").strip()
    akey = (b.get("anthropic_key") or "").strip()
    api_id = str(b.get("api_id") or "").strip()
    api_hash = (b.get("api_hash") or "").strip()
    owner = (b.get("owner") or "").strip()[:40]
    if not gapi_token:
        return err("Gapi токенини қўйинг")
    g = Gapi(gapi_token)
    try:
        u = await g.usage()
    except BalanceEmpty:
        u = {"available_g": 0}
    except GapiError as e:
        return err("Gapi токени нотўғри" if e.status == 401 else f"Gapi хатоси: {e}")
    except Exception as e:
        return err(f"Gapi'га уланиб бўлмади: {e}")
    finally:
        await g.close()
    if not akey:
        return err("Claude API калитини қўйинг")
    import anthropic
    try:
        model = await pick_haiku(anthropic.AsyncAnthropic(api_key=akey))
    except anthropic.AuthenticationError:
        return err("Claude API калити нотўғри")
    except Exception as e:
        return err(f"Claude API хатоси: {e}")
    if not api_id.isdigit() or len(api_hash) < 20:
        return err("Telegram api_id (рақам) ва api_hash ни тўғри қўйинг")
    changed_tg = (M.cfg.get("api_id"), M.cfg.get("api_hash")) != (api_id, api_hash)
    M.cfg.update(gapi_token=gapi_token, anthropic_key=akey, model=model,
                 api_id=api_id, api_hash=api_hash, owner=owner)
    save_cfg(M.cfg)
    if changed_tg and M.tg:
        await M.tg.disconnect()
        M.tg = None
    log.info("Калитлар сақланди. Gapi баланси: %s g. Модель: %s", u.get("available_g"), model)
    if await M.tg_authorized():
        asyncio.create_task(safe_start())
    return web.json_response({"ok": True, "balance": u.get("available_g"), "model": model})


async def send_phone(request):
    phone = "".join(ch for ch in (await request.json()).get("phone", "") if ch.isdigit() or ch == "+")
    if not M.cfg.get("api_id"):
        return err("Аввал 1-қадамни тугатинг")
    try:
        tg = await M.tg_client()
        r = await tg.send_code_request(phone)
    except PhoneNumberInvalidError:
        return err("Телефон рақами нотўғри. Масалан: +998901234567")
    except FloodWaitError as e:
        return err(f"Telegram кутишни сўради: {e.seconds} сониядан кейин уриниб кўринг")
    except Exception as e:
        return err(f"Telegram хатоси: {e}")
    M.phone_hash = r.phone_code_hash
    M.cfg["phone"] = phone
    return web.json_response({"ok": True})


async def send_code(request):
    b = await request.json()
    code = "".join(ch for ch in b.get("code", "") if ch.isdigit())
    tg = await M.tg_client()
    try:
        await tg.sign_in(M.cfg.get("phone"), code, phone_code_hash=M.phone_hash)
    except SessionPasswordNeededError:
        return web.json_response({"ok": False, "need_password": True})
    except PhoneCodeInvalidError:
        return err("Код нотўғри")
    except PhoneCodeExpiredError:
        return err("Коднинг вақти ўтди. Рақамни қайта юборинг")
    except Exception as e:
        return err(f"Telegram хатоси: {e}")
    asyncio.create_task(safe_start())
    return web.json_response({"ok": True})


async def send_password(request):
    pw = (await request.json()).get("password", "")
    tg = await M.tg_client()
    try:
        await tg.sign_in(password=pw)
    except PasswordHashInvalidError:
        return err("Парол нотўғри")
    except Exception as e:
        return err(f"Telegram хатоси: {e}")
    asyncio.create_task(safe_start())
    return web.json_response({"ok": True})


async def voice(_):
    if not M.cfg.get("gapi_token"):
        return err("Аввал Gapi токенини қўйинг")
    g = M.gapi or Gapi(M.cfg["gapi_token"])
    try:
        f = await M.greeting_file(g)
    except GapiError as e:
        if isinstance(e, BalanceEmpty):
            return err("Gapi баланси тугади")
        return err("Gapi токени нотўғри" if e.status == 401 else f"Gapi хатоси: {e.code}")
    finally:
        if g is not M.gapi:
            await g.close()
    return web.FileResponse(f, headers={"Content-Type": "audio/wav", "Cache-Control": "no-store"})


async def safe_start():
    try:
        await M.start_bot()
    except Exception:
        log.exception("Маликани ишга тушириб бўлмади")


async def on_startup(_):
    if os.environ.get("MALIKA_OPEN"):
        import webbrowser
        port = int(os.environ.get("MALIKA_PORT", "8080"))
        asyncio.get_running_loop().call_later(
            2, webbrowser.open, f"http://127.0.0.1:{port}/#{KEY}")
    c = M.cfg
    if c.get("gapi_token") and c.get("anthropic_key") and await M.tg_authorized():
        asyncio.create_task(safe_start())


def main():
    app = web.Application(middlewares=[guard])
    app.add_routes([web.get("/", index), web.get("/api/status", status),
                    web.post("/api/keys", save_keys), web.post("/api/phone", send_phone),
                    web.post("/api/code", send_code), web.post("/api/password", send_password),
                    web.get("/api/voice", voice)])
    app.on_startup.append(on_startup)
    host = os.environ.get("MALIKA_HOST", "127.0.0.1")
    port = int(os.environ.get("MALIKA_PORT", "8080"))
    (DATA / "local_link.txt").write_text(f"http://127.0.0.1:{port}/#{KEY}\n")
    log.info("Созлаш саҳифаси: http://%s:%s/#%s", host, port, KEY)
    web.run_app(app, host=host, port=port, print=None)


if __name__ == "__main__":
    main()
