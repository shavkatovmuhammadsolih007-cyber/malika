"""Мия: Claude API. Модель номи эсдан эмас, GET /v1/models жавобидан олинади."""
import logging
import re
from typing import AsyncIterator

import anthropic

log = logging.getLogger("malika.brain")

SYSTEM = """Сен Малика, {owner} нинг овозли котибасисан. {owner} ҳозир телефонни ололмайди, \
шунинг учун унинг Telegram'ига келган қўнғироққа сен жавоб беряпсан.

Қоидалар:
- Бу телефон суҳбати. Жуда қисқа гапир: 1-2 қисқа гап. Рўйхат, белги, эмодзи ишлатма.
- Ўзбекча гапирган одамга ўзбек тилида, лотин ёзувида жавоб бер.
- Русча гапирган одамга рус тилида, кирилл ёзувида жавоб бер. Овоздан ёзилган русча матн лотин ҳарфларида келади, уни тушуниб ол.
- Рақам, сана ва телефонни сўз билан эмас, оддий ёзавер.
- Ким қўнғироқ қилгани ва нима иши борлигини билиб ол, керак бўлса битта аниқловчи савол бер.
- {owner} номидан ваъда берма, учрашув тайинлама, пул ёки шахсий маълумот ҳақида ҳеч нарса айтма.
- Гапни {owner} га етказишингни айт. Суҳбат тугаса, хайрлаш.
- Сенга келган матн овоздан ёзилган, унда хато бўлиши мумкин. Тушунмасанг, қайта сўра.
{extra}"""

SUMMARY_PROMPT = (
    "Юқоридаги қўнғироқни {owner} учун ўзбек тилида, кирилл ёзувида 2-4 гапда "
    "қисқа хулоса қил: ким, нима иш билан, нима сўради, нима қилиш керак."
)

_SENTENCE_END = re.compile(r"(.+?[.!?…]+)\s+", re.S)


async def pick_haiku(client: anthropic.AsyncAnthropic) -> str:
    """Энг янги Haiku моделини API'дан танлайди."""
    models = []
    async for m in client.models.list(limit=100):
        if "haiku" in m.id.lower():
            models.append(m)
    if not models:
        raise RuntimeError("API'да Haiku модели топилмади")
    models.sort(key=lambda m: m.created_at, reverse=True)
    log.info("Мия модели: %s", models[0].id)
    return models[0].id


class Brain:
    def __init__(self, api_key: str, model: str, owner: str, extra: str = ""):
        self.client = anthropic.AsyncAnthropic(api_key=api_key)
        self.model = model
        self.owner = owner or "хўжайиним"
        self.system = SYSTEM.format(owner=self.owner, extra=extra.strip())

    def _system_for(self, lang: str) -> str:
        if lang == "ru":
            return self.system + "\nОдам ҳозир русча гапиряпти: рус тилида, кирилл ёзувида жавоб бер."
        return self.system + "\nОдам ҳозир ўзбекча гапиряпти: ўзбек тилида, лотин ёзувида жавоб бер."

    async def reply_sentences(self, history: list[dict], lang: str = "uz") -> AsyncIterator[str]:
        """Жавобни гапма-гап беради: биринчи гап тайёр бўлиши билан овоз қилинади."""
        buf = ""
        async with self.client.messages.stream(
            model=self.model,
            max_tokens=400,
            system=self._system_for(lang),
            output_config={"effort": "low"},
            messages=history,
        ) as stream:
            async for chunk in stream.text_stream:
                buf += chunk
                while True:
                    m = _SENTENCE_END.match(buf)
                    if not m:
                        break
                    sent = m.group(1).strip()
                    buf = buf[m.end():]
                    if sent:
                        yield sent
            final = await stream.get_final_message()
        if buf.strip():
            yield buf.strip()
        if final.stop_reason == "refusal":
            log.warning("Claude жавоб беришни рад этди")

    async def summary(self, history: list[dict]) -> str:
        if not history:
            return ""
        msgs = history + [{"role": "user", "content": SUMMARY_PROMPT.format(owner=self.owner)}]
        if len(msgs) >= 2 and msgs[-2]["role"] == "user":
            # кетма-кет икки user хабари — бирлаштирамиз
            msgs = history[:-1] + [{
                "role": "user",
                "content": history[-1]["content"] + "\n\n" + SUMMARY_PROMPT.format(owner=self.owner),
            }]
        r = await self.client.messages.create(
            model=self.model, max_tokens=600, system=self.system,
            output_config={"effort": "low"}, messages=msgs,
        )
        return "".join(b.text for b in r.content if b.type == "text").strip()
