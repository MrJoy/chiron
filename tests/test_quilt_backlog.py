"""Saved results must never appear as fresh work when the mirror starts at zero."""

import io
import json
import os
import random
import unittest
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.validator_mirror import Transcript, mirror


def result(text: str) -> str:
    block = {"type": "tool_result", "content": text}
    return json.dumps({"type": "user", "message": {"content": [block]}}) + "\n"


class TestQuiltBacklog(unittest.TestCase):
    def test_zero_at_startup(self) -> None:
        for count in (1, 4):
            with self.subTest(count=count), TemporaryDirectory() as directory:
                path = Path(directory) / "session.jsonl"
                saved = "".join(result(f"Border Star pass {i} patch") for i in range(1, count + 1))
                path.write_text(saved)
                out = io.StringIO()
                mirror(
                    Transcript(path),
                    path.with_name("inbox"),
                    stdin=io.StringIO(),
                    stdout=out,
                    poll_seconds=0,
                    backlog_rows=0,
                    passes=(),
                )
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(path.read_text(), saved)

    def test_saved_and_live_results(self) -> None:
        for seed in range(10):
            rng = random.Random(seed)
            for action in range(50):
                limit = rng.choice([0, 1, 2, 40, rng.randint(3, 60)])
                with self.subTest(seed=seed, action=action, limit=limit):
                    self.check_session(rng, limit)

    def check_session(self, rng: random.Random, limit: int) -> None:
        titles = [
            "Blue Star pass 1 patch",
            "Gold Star pass 1 skipped",
            "Blue Star pass 2 patch",
            "",
            "x" * 800,
        ]
        saved = [rng.choice(titles) for _ in range(rng.randrange(65))]
        live = rng.sample(titles, len(titles))
        history = "".join(map(result, saved))
        first = result(live[0])
        split = rng.randrange(1, len(first))
        out = io.StringIO()
        expected = saved[max(0, len(saved) - limit) :]

        def check_output() -> None:
            lines = [text if len(text) <= 500 else text[:497] + "..." for text in expected]
            self.assertEqual(out.getvalue(), "".join(f"result: {line}\n" for line in lines))

        def polls() -> Iterator[int]:
            check_output()
            yield 0
            check_output()
            for index, text in enumerate(live):
                with path.open("a") as writer:
                    writer.write(first[split:] if index == 0 else result(text))
                expected.append(text)
                yield index + 1
                check_output()
            yield len(live) + 1

        with TemporaryDirectory() as directory:
            path = Path(directory) / "session.jsonl"
            path.write_text(history + first[:split])
            with open(os.devnull) as stdin:
                mirror(
                    Transcript(path),
                    path.with_name("inbox"),
                    stdin=stdin,
                    stdout=out,
                    poll_seconds=0,
                    backlog_rows=limit,
                    passes=polls(),
                )
            check_output()
            self.assertEqual(path.read_text(), history + "".join(map(result, live)))
