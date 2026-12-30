"""P1. Doctor must identify launch blockers without repairing the caller's files."""

import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.install import COMMANDS, Layout, render_launcher, render_loader

ROOT = Path(__file__).resolve().parents[1]


def executable(path, body):
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


class DoctorTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.home = Path(workspace.name).resolve()
        self.bin = self.home / ".local/bin"
        commands = self.home / ".claude/commands"
        venv = self.home / ".venv"
        for directory in (self.bin, commands, venv / "bin", self.home / "scripts"):
            directory.mkdir(parents=True)
        self.env = {"HOME": str(self.home), "PATH": str(self.bin), "PYTHONDONTWRITEBYTECODE": "1"}
        shutil.copy(ROOT / "scripts/install.py", self.home / "scripts")
        shutil.copy(ROOT / "Makefile", self.home)
        shutil.copy(ROOT / "pyproject.toml", self.home)
        (venv / ".factory-deps").touch()
        for path in (venv / "bin/python", self.bin / "python3"):
            path.symlink_to(sys.executable)
        layout = Layout(self.home, venv, self.bin, commands)
        launcher = self.bin / "factory"
        launcher.write_text(render_launcher(layout))
        launcher.chmod(0o755)
        for name, source in COMMANDS:
            prompt = self.home / source
            prompt.parent.mkdir(exist_ok=True)
            prompt.write_text("Fixture prompt.\n")
            (commands / f"{name}.md").write_text(render_loader(layout, name, source))
        for tool in ("git", "tmux", "claude", "codex", "timeout"):
            executable(self.bin / tool, "exit 0")
        executable(self.bin / "kin", 'echo "kin 0.48.0 (Kindex)"')
        executable(self.bin / "kindex-lite", 'test "$*" = --help')

    def snapshot(self):
        # A rewrite of identical content also violates the read-only promise.
        return {
            path.relative_to(self.home): (info.st_mode, info.st_mtime_ns, info.st_ino, info.st_size)
            for path in self.home.rglob("*")
            for info in (path.lstat(),)
        }

    def doctor(self, *, make=False):
        argv = [sys.executable, "-B", "scripts/install.py", "doctor"]
        if make:
            argv = [shutil.which("make") or "make", "doctor"]
        before = self.snapshot()
        result = subprocess.run(
            argv,
            cwd=self.home,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=16,
        )
        self.assertEqual(before, self.snapshot())
        self.assertNotIn("Traceback", result.stderr)
        return result

    def ready(self, *, make=False, warnings=()):
        result = self.doctor(make=make)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("doctor: READY", result.stdout)
        self.assertNotIn("NOT READY", result.stdout)
        reported = {
            line.split()[1] for line in result.stdout.splitlines() if line.split()[:1] == ["warn"]
        }
        self.assertEqual(reported, set(warnings), result.stdout)

    def blocked(self, tool, *, make=False):
        result = self.doctor(make=make)
        if make:
            self.assertGreater(result.returncode, 0, result)
        else:
            self.assertEqual(result.returncode, 1, result)
        self.assertIn("doctor: NOT READY", result.stdout)
        self.assertNotIn("doctor: READY", result.stdout)
        failures = [
            line.split(maxsplit=2)
            for line in result.stdout.splitlines()
            if line.split()[:1] == ["fail"]
        ]
        self.assertEqual([row[1] for row in failures], [tool], result.stdout)
        advice = " ".join(
            line.lower() for line in result.stdout.splitlines() if tool in line.lower()
        )
        self.assertTrue(
            any(word in advice for word in ("install", "upgrade", "set factory_")), result.stdout
        )

    def test_missing_kindex_blocks_launch(self):
        (self.bin / "kindex-lite").unlink()
        self.blocked("kindex")

    def test_minimum_version_ready(self):
        self.ready()

    def test_older_version_blocks_launch(self):
        executable(self.bin / "kin", 'echo "kin 0.47.99 (Kindex)"')
        self.blocked("kindex")

    def test_unknown_version_blocks_launch(self):
        executable(self.bin / "kin", "echo unknown")
        self.blocked("kindex")

    def test_failed_version_command_cannot_certify_server(self):
        executable(self.bin / "kin", "echo 'kin 0.49.0'; exit 1")
        self.blocked("kindex")

    def test_failed_server_help_blocks_launch(self):
        executable(self.bin / "kindex-lite", 'if [ "$*" = --help ]; then exit 1; fi')
        self.blocked("kindex")

    def test_selected_server_outside_path(self):
        tools = self.home / "other tools"
        tools.mkdir()
        selected = tools / "server"
        (self.bin / "kindex-lite").rename(selected)
        (self.bin / "kin").rename(tools / "kin")
        self.env["FACTORY_KINDEX_LITE_BIN"] = str(selected)
        self.ready()

    def test_bad_server_override_cannot_fall_back_to_path(self):
        selected = self.home / "disabled"
        selected.write_text("not executable")
        self.env["FACTORY_KINDEX_LITE_BIN"] = str(selected)
        self.blocked("kindex")

    def test_filesystem_error_has_remedy(self):
        self.env["FACTORY_KINDEX_LITE_BIN"] = str(self.home / ("x" * 300))
        self.blocked("kindex")

    def test_missing_tmux_blocks_launch(self):
        (self.bin / "tmux").unlink()
        self.blocked("tmux")

    def test_missing_tmux_override_cannot_fall_back_to_path(self):
        self.env["FACTORY_TMUX"] = str(self.home / "missing")
        self.blocked("tmux")

    def test_selected_tmux_outside_path(self):
        selected = self.home / "alternate client"
        (self.bin / "tmux").rename(selected)
        self.env["FACTORY_TMUX"] = str(selected)
        self.ready()

    def test_optional_tools_warn_without_blocking(self):
        for name in ("timeout", "claude"):
            (self.bin / name).unlink()
        self.ready(warnings=("timeout", "claude"))

    def test_selected_server_must_answer_help_even_with_healthy_path(self):
        tools = self.home / "other tools"
        tools.mkdir()
        selected = tools / "kindex-lite"
        executable(selected, 'if [ "$*" = --help ]; then exit 1; fi')
        executable(tools / "kin", 'echo "kin 0.48.1 (Kindex)"')
        self.env["FACTORY_KINDEX_LITE_BIN"] = str(selected)
        self.blocked("kindex")

    def test_missing_version_tool_blocks_launch(self):
        (self.bin / "kin").unlink()
        self.blocked("kindex")

    def test_make_propagates_doctor_failure(self):
        self.ready(make=True)
        (self.bin / "tmux").unlink()
        self.blocked("tmux", make=True)

    def check_deadline(self, tool, probe):
        # A probe that would succeed after 12 seconds must be cut off at ten.
        executable(self.bin / tool, probe + "\nexec /bin/sleep 12")
        start = time.monotonic()
        self.blocked("kindex")
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 10)


    def test_help_deadline(self):
        self.check_deadline("kindex-lite", 'test "$*" = --help || exit 2')

    def test_version_deadline(self):
        self.check_deadline("kin", 'test "$*" = --version || exit 2\necho "kin 0.48.1"')
