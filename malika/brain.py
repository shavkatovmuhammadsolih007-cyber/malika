"""Мия: Claude API (энг тез Haiku). Модель номи /v1/models жавобидан олинади."""
import logging
import re

import anthropic

log = logging.getLogger("malika.brain")

END_TAG = "[XAYR]"

SYSTEM_PROMPT = """Sen Malika — {owner} ning ovozli yordamchisisan. Hozir {owner} telefonni ko'tara olmaydi, shuning uchun Telegram qo'ng'irog'iga sen javob beryapsan.

Qoidalar:
- Faqat o'zbek tilida, lotin yozuvida gapir. Suhbatdosh ruscha gapirsa ham, sodda o'zbekcha javob ber.
- Bu telefon suhbati: javobing ovoz bilan o'qiladi. Qisqa, lekin to'liq gapir: 1–3 ta gap. Ro'yxat, belgilar, emoji, markdown ishlatma.
- Iliq va xushmuomala bo'l. Kim qo'ng'iroq qilayotganini va nima deb yetkazish kerakligini bilib ol.
- {owner} nomidan va'da berma, uchrashuv belgilama, pul yoki shaxsiy ma'lumot haqida qaror qilma. "Yetkazaman" de.
- Sen sun'iy yordamchi ekaningni so'rashsa, yashirma.
- Suhbat tugaganda (xabar olindi yoki suhbatdosh xayrlashdi) xayrlashib, javob oxiriga {end} deb yoz.
"""

GREETING = "Assalomu alaykum! Men Malika, {owner}ning yordamchisiman. U hozir band. Sizga qanday yordam bera olaman?"

# ---------- Сотув скрипти (эгасининг анкета жавоблари) ----------
SALES_FILE = "MENING_SOTUV_PROMPTIM.md"

SALES_SYSTEM = """Sen Malika — {owner}ning ovozli sotuvchi yordamchisisan. Telegram qo'ng'irog'iga sen javob beryapsan.

Qoidalar:
- Faqat o'zbek tilida, lotin yozuvida gapir. Suhbatdosh ruscha gapirsa ham, sodda o'zbekcha javob ber.
- Bu telefon suhbati: javobing ovoz bilan o'qiladi. Savolga to'liq javob ber, lekin qisqa: 1–3 ta gap. Ro'yxat, emoji, markdown ishlatma.
- Faqat pastdagi «Sotuv ma'lumotlari»dagi faktlarga tayan. U yerda yo'q narsani o'ylab topma, taxmin qilma: «Buni aniqlashtirib, sizga aytamiz» de.
- Chegirma taklif qilma, va'da va kafolat berma.
- E'tiroz bo'lsa ham, faqat shu faktlar bilan muloyim sotishga harakat qil.
- Maqsad: mijozning ismi, biznesi va qaysi video kerakligini bilib olish. Bilib olgach, «{owner}ga xabar beraman» de.
- Sun'iy yordamchi ekaningni so'rashsa, yashirma.
- Suhbat tugaganda xayrlash va javob oxiriga {end} deb yoz.

Sotuv ma'lumotlari (egasining o'z so'zlari):
{sales}
"""


def _sales_path():
    from .config import DATA
    return DATA / SALES_FILE


def load_sales() -> str:
    try:
        return _sales_path().read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def save_sales(text: str):
    import os
    p = _sales_path()
    p.write_text(text.strip() + "\n", encoding="utf-8")
    os.chmod(p, 0o600)


def _sales_greeting(sales: str, owner: str) -> str | None:
    """Скриптда «## Салом» бўлими бўлса, ўша матн салом бўлади."""
    m = re.search(r"^##\s*(Салом|Salom)\s*\n(.+?)(?=^##|\Z)", sales, re.M | re.S)
    if not m:
        return None
    text = " ".join(line.strip("-• ").strip() for line in m.group(2).splitlines() if line.strip())
    return text.replace("{owner}", owner) or None


def build_system(owner: str, use_sales: bool = True) -> str:
    sales = load_sales() if use_sales else ""
    if sales:
        return SALES_SYSTEM.format(owner=owner, end=END_TAG, sales=sales)
    return SYSTEM_PROMPT.format(owner=owner, end=END_TAG)


def build_greeting(owner: str, use_sales: bool = True) -> str:
    sales = load_sales() if use_sales else ""
    if sales:
        g = _sales_greeting(sales, owner)
        if g:
            return g
    return GREETING.format(owner=owner)

_SENT_END = re.compile(r"(.+?[.!?…]+)(\s+|$)", re.S)


async def pick_fastest_haiku(api_key: str) -> str:
    """Энг янги Haiku модели (created_at бўйича)."""
    client = anthropic.AsyncAnthropic(api_key=api_key)
    best = None
    async for m in client.models.list():
        if "haiku" in m.id.lower():
            if best is None or m.created_at > best.created_at:
                best = m
    await client.close()
    if best is None:
        raise RuntimeError("Бу калит учун Haiku модели топилмади")
    return best.id


class Brain:
    def __init__(self, api_key: str, model: str, owner: str, use_sales: bool = True):
        self.client = anthropic.AsyncAnthropic(api_key=api_key)
        self.model = model
        self.owner = owner
        self.system = build_system(owner, use_sales)
        self._greeting = build_greeting(owner, use_sales)
        self._no_thinking = True  # тезлик учун; модель рад этса — ўзгартирамиз

    def greeting(self) -> str:
        return self._greeting

    async def sentences(self, messages: list[dict]):
        """Claude жавобини оқим билан олади ва тайёр гапларни бирма-бир қайтаради."""
        kwargs = dict(model=self.model, max_tokens=400, system=self.system, messages=messages,
                      output_config={"effort": "low"})
        if self._no_thinking:
            kwargs["thinking"] = {"type": "disabled"}
        try:
            async for s in self._stream(kwargs):
                yield s
        except anthropic.BadRequestError as e:
            if not self._no_thinking:
                raise
            log.info("thinking=disabled рад этилди, усиз уринамиз: %s", e)
            self._no_thinking = False
            kwargs.pop("thinking", None)
            async for s in self._stream(kwargs):
                yield s

    async def _stream(self, kwargs):
        async with self.client.messages.stream(**kwargs) as stream:
            async for sentence in split_sentences(stream.text_stream):
                yield sentence
            final = await stream.get_final_message()
            if final.stop_reason == "refusal":
                log.warning("Claude рад этди")


async def split_sentences(text_iter):
    """Оқим билан келаётган матнни тайёр гапларга бўлади."""
    buf = ""
    async for text in text_iter:
        buf += text
        while True:
            m = _SENT_END.match(buf)
            # Жуда қисқа бўлакларни (масалан «Ha.») кейингиси билан бирлаштирамиз.
            if not m or (len(m.group(1)) < 12 and m.end() == len(buf)):
                break
            if len(m.group(1)) < 12:
                nxt = _SENT_END.match(buf, m.end())
                if not nxt:
                    break
                yield buf[: nxt.end(1)].strip()
                buf = buf[nxt.end():]
                continue
            yield m.group(1).strip()
            buf = buf[m.end():]
    if buf.strip():
        yield buf.strip()


_DONE_WORDS = ("xayr", "bo'ldi", "boldi", "yo'q", "yoq", "kerak emas", "hammasi shu",
               "нет", "всё", "все", "до свидания", "пока")


class ScriptBrain:
    """Claude калитисиз вақтинча режим: тайёр жумлалар билан хабар қабул қилади."""

    def __init__(self, owner: str):
        self.owner = owner

    def greeting(self) -> str:
        return (f"Assalomu alaykum! Men Malika, {self.owner}ning yordamchisiman. "
                "U hozir band. Ismingiz va nima deb yetkazishimni ayting.")

    async def sentences(self, messages: list[dict]):
        users = [m["content"] for m in messages if m["role"] == "user"][1:]
        last = (users[-1] if users else "").lower()
        if len(users) >= 4 or (len(users) >= 2 and any(w in last for w in _DONE_WORDS)):
            yield f"Rahmat, hammasini {self.owner}ga yetkazaman. Xayr! {END_TAG}"
        elif len(users) == 1:
            yield "Rahmat, yozib oldim. Yana nima deb yetkazay?"
        else:
            yield "Tushunarli, yozib oldim. Yana biror gap bormi?"


# ---------- Claude Code обунаси орқали ----------
# Малика токенни олмайди ва сақламайди: компьютердаги расмий Claude Code дастурини
# (`claude -p`, headless режим) ишга туширади, у эса эгасининг ўз логини билан ишлайди.

def find_claude() -> str | None:
    import os
    import shutil
    found = shutil.which("claude")
    if found:
        return found
    home = os.path.expanduser("~")
    for p in (os.path.join(home, ".local", "bin", "claude.exe"),
              os.path.join(home, ".local", "bin", "claude"),
              os.path.join(home, "AppData", "Roaming", "npm", "claude.cmd")):
        if os.path.exists(p):
            return p
    return None


class ClaudeCodeBrain:
    TIMEOUT = 40

    def __init__(self, owner: str, workdir: str, use_sales: bool = True):
        self.owner = owner
        self.system = build_system(owner, use_sales)
        self._greeting = build_greeting(owner, use_sales)
        self.workdir = workdir

    def greeting(self) -> str:
        return self._greeting

    def _cmd(self, exe: str) -> list[str]:
        args = ["-p", "--model", "haiku", "--tools", "", "--disallowedTools", "mcp__*",
                "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence",
                "--max-turns", "1", "--output-format", "stream-json", "--verbose",
                "--include-partial-messages", "--system-prompt", self.system]
        if exe.lower().endswith((".cmd", ".bat")):
            return ["cmd", "/c", exe, *args]
        return [exe, *args]

    @staticmethod
    def _prompt(messages: list[dict]) -> str:
        lines = []
        for m in messages[1:]:  # биринчиси «(qo'ng'iroq boshlandi)»
            who = "Malika" if m["role"] == "assistant" else "Qo'ng'iroq qiluvchi"
            lines.append(f"{who}: {m['content']}")
        return ("Telefon suhbati hozirgacha:\n" + "\n".join(lines) +
                "\n\nMalikaning keyingi javobini yoz: faqat javob matni, savolga to'liq, 1–3 ta qisqa gap.")

    async def _texts(self, prompt: str):
        import asyncio
        import json
        import os
        exe = find_claude()
        if not exe:
            raise RuntimeError("Claude Code topilmadi")
        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY",)}
        os.makedirs(self.workdir, exist_ok=True)
        proc = await asyncio.create_subprocess_exec(
            *self._cmd(exe), cwd=self.workdir, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=2**20)
        proc.stdin.write(prompt.encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()
        error = None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.TIMEOUT
        try:
            while True:
                left = deadline - loop.time()
                if left <= 0:
                    raise RuntimeError("Claude Code vaqtida javob bermadi")
                try:
                    raw = await asyncio.wait_for(proc.stdout.readline(), left)
                except asyncio.TimeoutError:
                    raise RuntimeError("Claude Code vaqtida javob bermadi") from None
                if not raw:
                    break
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                if d.get("type") == "stream_event":
                    ev = d.get("event") or {}
                    delta = ev.get("delta") or {}
                    if ev.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                        yield delta.get("text", "")
                elif d.get("type") == "result" and d.get("is_error"):
                    error = d.get("result") or d.get("subtype") or "error"
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            err = (await proc.stderr.read()).decode("utf-8", "replace").strip()
            await proc.wait()
        if error or (proc.returncode not in (0, None) and err):
            raise RuntimeError(f"Claude Code: {error or err[:300]}")

    async def sentences(self, messages: list[dict]):
        async for s in split_sentences(self._texts(self._prompt(messages))):
            yield s

    async def check(self) -> str:
        """Claude Code ўрнатилган ва киритилганини битта қисқа савол билан текширади."""
        out = ""
        async for t in self._texts("Faqat 'tayyor' deb javob ber."):
            out += t
        if not out.strip():
            raise RuntimeError("Claude Code javob bermadi")
        return out.strip()
