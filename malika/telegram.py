"""Telegram шахсий аккаунти (Kurigram/Pyrogram) + py-tgcalls 3.x: кирувчи қўнғироқлар."""
import asyncio
import logging

from pyrogram import Client
from pyrogram.errors import SessionPasswordNeeded
from pytgcalls import PyTgCalls
from pytgcalls import filters as fl
from pytgcalls.types import (ChatUpdate, Device, Direction, ExternalMedia, MediaStream,
                             RecordStream, StreamFrames)
from pytgcalls.types.raw import AudioParameters

from .call import RATE, CallSession
from .config import DATA

log = logging.getLogger("malika.tg")

AUDIO = AudioParameters(bitrate=RATE, channels=1)


class Telegram:
    def __init__(self, app_ctx):
        self.ctx = app_ctx           # Malika (main) — gapi/brain шу ерда
        self.client: Client | None = None
        self.calls: PyTgCalls | None = None
        self.running = False
        self.me_name = ""
        self._phone = None
        self._code_hash = None
        self.sessions: dict[int, CallSession] = {}

    # ---------- кириш ----------
    def _make_client(self, api_id: int, api_hash: str):
        self.client = Client("malika", api_id=api_id, api_hash=api_hash, workdir=str(DATA),
                             device_model="Malika", app_version="1.0")

    async def try_start(self) -> bool:
        cfg = self.ctx.cfg
        if self.running or not cfg.get("tg_api_id"):
            return self.running
        if self.client is None:
            self._make_client(int(cfg["tg_api_id"]), cfg["tg_api_hash"])
        if not self.client.is_connected:
            authorized = await self.client.connect()
        else:
            authorized = bool(await self.client.storage.user_id())
        if not authorized:
            return False
        await self.client.disconnect()
        await self._start_calls()
        return True

    async def send_code(self, api_id: int, api_hash: str, phone: str):
        if self.client is not None and self.client.is_connected:
            await self.client.disconnect()
        self._make_client(api_id, api_hash)
        authorized = await self.client.connect()
        if authorized:
            await self.client.disconnect()
            await self._start_calls()
            return "done"
        send = getattr(self.client, "send_phone_number_code", None) or self.client.send_code
        sent = await send(phone)
        self._phone, self._code_hash = phone, sent.phone_code_hash
        return "code_sent"

    async def sign_in(self, code: str):
        try:
            await self.client.sign_in(self._phone, self._code_hash, code.strip())
        except SessionPasswordNeeded:
            return "password_needed"
        await self._after_login()
        return "done"

    async def check_password(self, password: str):
        await self.client.check_password(password)
        await self._after_login()
        return "done"

    async def _after_login(self):
        await self.client.disconnect()
        await self._start_calls()

    # ---------- қўнғироқлар ----------
    async def _start_calls(self):
        self.calls = PyTgCalls(self.client)
        self.calls.on_update(fl.chat_update(ChatUpdate.Status.INCOMING_CALL))(self._on_incoming)
        self.calls.on_update(fl.chat_update(ChatUpdate.Status.LEFT_CALL))(self._on_left)
        self.calls.on_update(fl.stream_frame(Direction.INCOMING, Device.MICROPHONE))(self._on_frames)
        await self.calls.start()
        me = await self.client.get_me()
        self.me_name = me.first_name or "egasi"
        self.running = True
        log.info("Telegram уланди: %s. Малика қўнғироқларни кутяпти.", self.me_name)
        asyncio.create_task(self.warm_up())

    async def warm_up(self):
        """Саломни олдиндан овоз қилиб қўямиз: қўнғироқда дарҳол янграйди."""
        gapi = self.ctx.gapi
        if gapi is None or not self.me_name:
            return
        from .call import FALLBACK
        for use_sales in (True, False):
            try:
                await gapi.tts_cached(self.ctx.brain(self.me_name, use_sales=use_sales).greeting(),
                                      48000)
            except Exception as e:
                log.warning("Саломни олдиндан тайёрлаб бўлмади: %s", e)
                return
        try:
            await gapi.tts_cached(FALLBACK, 48000)
        except Exception:
            pass
        log.info("Салом олдиндан тайёр — қўнғироқда дарҳол янграйди")

    async def _on_incoming(self, _, update: ChatUpdate):
        chat_id = update.chat_id
        if self.sessions:
            log.info("Бошқа суҳбат кетяпти, %s қўнғироғи олинмади", chat_id)
            return
        gapi = self.ctx.gapi
        if gapi is None:
            log.warning("Gapi токени йўқ — қўнғироқ олинмади")
            return
        try:
            usage = await gapi.usage()
            if float(usage.get("available_g", 0)) < 1:
                log.error("Gapi баланси тугади")
                return
        except Exception as e:
            log.error("Gapi текширувида хато, қўнғироқ олинмади: %s", e)
            return
        caller = str(chat_id)
        is_contact = False
        try:
            u = await self.client.get_users(chat_id)
            caller = " ".join(x for x in [u.first_name, u.last_name] if x) or caller
            is_contact = bool(getattr(u, "is_contact", False))
        except Exception:
            pass
        # Дўстлар ва яқинлар (Telegram контактлари) билан — ҳар доимгидек, сотувсиз.
        brain = self.ctx.brain(self.me_name, use_sales=not is_contact)
        log.info("Кирувчи қўнғироқ: %s (%s)", caller, "контакт" if is_contact else "янги одам")
        try:
            await self.calls.play(chat_id, MediaStream(ExternalMedia.AUDIO, AUDIO))
            await self.calls.record(chat_id, RecordStream(True, AUDIO))
        except Exception:
            log.exception("Қўнғироқни олиб бўлмади")
            return

        async def send_pcm(chunk: bytes):
            await self.calls.send_frame(chat_id, Device.MICROPHONE, chunk)

        async def hangup():
            await self.calls.leave_call(chat_id)

        s = CallSession(chat_id, caller, gapi, brain, send_pcm, hangup, self._session_done)
        self.sessions[chat_id] = s
        await asyncio.sleep(0.4)
        s.start()

    async def _on_frames(self, _, update: StreamFrames):
        s = self.sessions.get(update.chat_id)
        if s and update.frames:
            s.feed(update.frames[0].frame)

    async def _on_left(self, _, update: ChatUpdate):
        s = self.sessions.get(update.chat_id)
        if s:
            await s.close("discarded")

    async def _session_done(self, s: CallSession):
        self.sessions.pop(s.chat_id, None)
        lines = [ln for ln in s.transcript if ln]
        if len(lines) <= 1:
            return
        text = f"📞 Malika: {s.caller} bilan suhbat\n\n" + "\n".join(lines)
        try:
            await self.client.send_message("me", text[:4000])
            log.info("Суҳбат матни Telegram «Избранное»га юборилди")
        except Exception as e:
            log.warning("Хулосани юбориб бўлмади: %s", e)
