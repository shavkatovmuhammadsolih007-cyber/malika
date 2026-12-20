"""Қўнғироқ жараёнини Telegram, Gapi ва Claude'сиз синаш:  python tests/test_call.py"""
import asyncio
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from malika import call as C  # noqa: E402
from malika.brain import END_TAG, ScriptBrain  # noqa: E402
from malika.gapi import BalanceExhausted  # noqa: E402

SILENCE = b"\x00\x00" * 480


def speechlike(sec, rate=48000):
    t = np.arange(int(sec * rate)) / rate
    sig = sum(np.sin(2 * np.pi * f * t) for f in (180, 360, 540, 720, 1100))
    sig *= 0.6 + 0.4 * np.sin(2 * np.pi * 4 * t)
    sig += np.random.default_rng(1).standard_normal(len(t)) * 0.3
    return (sig / np.abs(sig).max() * 12000).astype(np.int16).tobytes()


class FakeGapi:
    def __init__(self, broke_after=None):
        self.n = 0
        self.tts_calls = 0
        self.broke_after = broke_after

    async def transcribe(self, pcm16):
        self.n += 1
        await asyncio.sleep(0.05)
        return f"{self.n}-gap", "uz"

    async def tts(self, text, rate):
        self.tts_calls += 1
        if self.broke_after is not None and self.tts_calls > self.broke_after:
            raise BalanceExhausted(429, "insufficient_balance")
        await asyncio.sleep(0.05)
        return b"\x01\x00" * int(rate * 0.3)


class FakeBrain:
    def __init__(self, fail=False):
        self.fail = fail

    def greeting(self):
        return "Assalomu alaykum!"

    async def sentences(self, msgs):
        if self.fail:
            raise RuntimeError("claude down")
        users = sum(1 for m in msgs if m["role"] == "user")
        yield "Rahmat, eshitdim."
        yield "Yetkazaman." + (f" {END_TAG}" if users >= 3 else "")


async def run(gapi, brain, turns=2):
    sent, hung, done = [], [], asyncio.Event()

    async def send(ch):
        sent.append(len(ch))

    async def hang():
        hung.append(1)

    async def ondone(s):
        done.set()

    s = C.CallSession(1, "Aziz", gapi, brain, send, hang, ondone)
    s.start()

    async def feed(pcm):
        for i in range(0, len(pcm), 960):
            s.feed(pcm[i:i + 960])
            await asyncio.sleep(0.01)

    await feed(SILENCE * 60)
    for _ in range(turns):
        if s.closed:
            break
        await feed(speechlike(1.0))
        await feed(SILENCE * 100)
        await asyncio.sleep(1.2)
    try:
        await asyncio.wait_for(done.wait(), 5)
    except asyncio.TimeoutError:
        await s.close("test")
    return s, sent, hung


async def main():
    # 1) Оддий суҳбат: икки гап, кейин «хайр» ва қўнғироқ ёпилади.
    s, sent, hung = await run(FakeGapi(), FakeBrain(), turns=3)
    assert hung, "Малика хайрлашгач қўнғироқни ёпиши керак"
    assert set(sent) == {960}, "ҳар кадр 960 байт (10 мс) бўлиши керак"
    assert "Aziz: 1-gap" in s.transcript and "Aziz: 2-gap" in s.transcript, s.transcript
    print("1 OK: суҳбат ва хайрлашиш")

    # 2) Claude хато берса, Малика жим қолмайди.
    s, sent, hung = await run(FakeGapi(), FakeBrain(fail=True), turns=1)
    assert f"Malika: {C.FALLBACK}" in s.transcript, s.transcript
    print("2 OK: хатода «qaytarib ayting» дейди")

    # 3) Gapi баланси тугаса, қўнғироқ ёпилади.
    s, sent, hung = await run(FakeGapi(broke_after=1), FakeBrain(), turns=1)
    assert hung and s.closed, "баланс тугаса қўнғироқ ёпилиши керак"
    print("3 OK: баланс тугаса қўнғироқ ёпилади")

    # 4) Claude калитисиз режим: тайёр жумлалар, 4-гапдан кейин хайрлашади.
    s, sent, hung = await run(FakeGapi(), ScriptBrain("Ali"), turns=5)
    assert hung and any("yozib oldim" in t for t in s.transcript), s.transcript
    print("4 OK: Claude'сиз режим")


if __name__ == "__main__":
    asyncio.run(main())
    print("Ҳамма синов ўтди.")
