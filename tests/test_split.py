"""Claude оқимини гапларга бўлишни синаш:  python tests/test_split.py"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from malika.brain import Brain  # noqa: E402


class FakeStream:
    def __init__(self, chunks):
        async def gen():
            for c in chunks:
                yield c
        self.text_stream = gen()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        pass

    async def get_final_message(self):
        class M:
            stop_reason = "end_turn"
        return M()


CASES = [
    (["Ha. Albatta, ", "yetkazaman! Yana", " nima? [XAYR]"], ["Ha. Albatta, yetkazaman!", "Yana nima? [XAYR]"]),
    (["Salom"], ["Salom"]),
    (["Bir. Ikki. Uch to'rt besh olti yetti."], ["Bir. Ikki.", "Uch to'rt besh olti yetti."]),
]


async def main():
    b = Brain("x", "m", "Ali")
    for chunks, want in CASES:
        b.client.messages.stream = lambda **k: FakeStream(chunks)
        got = [s async for s in b._stream({})]
        assert got == want, (got, want)
    print("Ҳамма синов ўтди.")


if __name__ == "__main__":
    asyncio.run(main())
