"""Regression cases for interrupted announcement writes."""

import fcntl
import io
import json
import pathlib
import sys
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from unittest.mock import patch

from harness import engagement_route as route


class InterruptedRegister(io.BytesIO):
    interrupted = False

    def write(self, data):
        if not self.interrupted:
            self.interrupted = True
            super().write(data[:12])
            raise OSError("interrupted append")
        return super().write(data)


class RegisterCases(unittest.TestCase):
    def announce(self, root):
        argv = ["route", "announce", "--root", root, "--action", "publish demo"]
        output, error = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", argv), redirect_stdout(output), redirect_stderr(error):
            status = route.main()
        return status, output.getvalue(), error.getvalue()

    def test_interrupted_retry(self):
        for previous in (b"", b'{"action":"previous"}\n'):
            with self.subTest(previous=previous):
                stream = InterruptedRegister(previous)
                stream.seek(0, io.SEEK_END)
                with (
                    patch.object(route, "run_engagement", return_value=route.INTERACTIVE),
                    patch.object(pathlib.Path, "mkdir"),
                    patch.object(route, "open", return_value=nullcontext(stream)),
                ):
                    status, output, error = self.announce("/fake")
                    self.assertEqual(status, 70)
                    self.assertEqual(output, "")
                    self.assertIn("interrupted append", error)
                    damaged = previous + b'{"action":"p'
                    self.assertEqual(stream.getvalue(), damaged)
                    status, output, error = self.announce("/fake")
                    self.assertEqual(status, 70)
                    self.assertEqual(output, "")
                    self.assertIn("unterminated", error)
                    self.assertEqual(stream.getvalue(), damaged)

    def test_overlapping_interrupt(self):
        class Stream(InterruptedRegister):
            busy = False

            def write(stream, data):
                if not stream.busy:
                    stream.busy = True
                    stream.inner = self.announce("/fake")
                return super().write(data)

        stream = Stream(b"{}\n")
        with (
            patch.object(route, "run_engagement", return_value=route.INTERACTIVE),
            patch.object(pathlib.Path, "mkdir"),
            patch.object(route, "open", return_value=nullcontext(stream)),
        ):
            outer = self.announce("/fake")
            self.assertEqual(outer[:2], (70, ""))
            self.assertIn("interrupted append", outer[2])
            self.assertEqual(stream.inner[:2], (70, ""))
            self.assertEqual(stream.getvalue(), b'{}\n{"action":"p')

    def test_busy_register(self):
        with tempfile.TemporaryDirectory() as root:
            path = pathlib.Path(root) / "registers" / route.SIDE_EFFECTS
            path.parent.mkdir()
            path.write_bytes(b"{}\n")
            with path.open("ab") as writer:
                fcntl.flock(writer, fcntl.LOCK_EX)
                self.assertEqual(self.announce(root)[:2], (70, ""))
                writer.write(b'{"action":"p')
            self.assertEqual(self.announce(root)[:2], (70, ""))
            self.assertEqual(path.read_bytes(), b'{}\n{"action":"p')

    def test_complete_register(self):
        with tempfile.TemporaryDirectory() as root:
            path = pathlib.Path(root) / "registers" / route.SIDE_EFFECTS
            path.parent.mkdir()
            previous = b'{"action":"previous"}\n'
            path.write_bytes(previous)
            status, output, error = self.announce(root)
            self.assertEqual(status, 0, error)
            data = path.read_bytes()
            self.assertEqual(data, previous + output.encode())
            record = json.loads(data[len(previous):])
            self.assertEqual(record["action"], "publish demo")
            self.assertEqual(record["disposition"], "proceeded")
