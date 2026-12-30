"""P1. Doctor must refuse installations that cannot start the lanes."""

import runpy
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/install.py"
API = runpy.run_path(str(SCRIPT))
COMMANDS = ("validate", "engineer", "test", "orchestrate", "build", "review")


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.bin = self.home / "bin"
        self.env = {"PATH": str(self.bin), "HOME": str(self.home)}
        self.layout = API["Layout"](
            self.home, self.home / ".venv", self.bin, self.home / ".claude/commands"
        )
        self.prepare_files()
        self.tool("git", "git version 2.45.0")
        self.tool("tmux", "tmux 3.4")
        self.tool("claude", "1.0.0")
        self.tool("timeout", "timeout (GNU coreutils) 9.5")
        self.tool("kindex-lite", "kindex-lite 0.48.1")
        self.tool("kin", "kin 0.48.1")

    def prepare_files(self):
        layout = self.layout
        self.bin.mkdir()
        layout.commands_dir.mkdir(parents=True)
        (layout.venv / "bin").mkdir(parents=True)
        (self.home / "prompts").mkdir()
        (self.home / "skills").mkdir()
        (self.home / "pyproject.toml").touch()
        (layout.venv / ".factory-deps").touch()
        self.tool(layout.venv / "bin/python", "3.12")
        layout.launcher.write_text(API["render_launcher"](layout))
        layout.launcher.chmod(0o755)
        for name in COMMANDS:
            source = "skills/review.md" if name == "review" else f"prompts/{name}.md"
            (self.home / source).write_text(f"# {name}\n")
            layout.loader(name).write_text(API["render_loader"](layout, name, source))

    def tool(self, name, output, code=0):
        path = self.bin / name
        path.write_text(f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(output)}\nexit {code}\n")
        path.chmod(0o755)

    def snapshot(self):
        return {
            path: (path.stat().st_mode, path.stat().st_mtime_ns,
                   path.read_bytes() if path.is_file() else None)
            for path in self.home.rglob("*")
        }

    def doctor(self, *, make=False):
        args = ["--root", str(self.home), "--bindir", str(self.bin)]
        command = [sys.executable, "-B", str(SCRIPT), "doctor", *args]
        if make:
            command = [
                "/usr/bin/make", "doctor", f"PY_BOOTSTRAP={shlex.quote(sys.executable)} -B",
                f"INSTALL_ARGS={shlex.join(args)}",
            ]
        before = self.snapshot()
        result = subprocess.run(
            command, cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(self.snapshot(), before)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def assert_ready(self):
        result = self.doctor()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("doctor: READY", result.stdout)
        self.assertNotIn("NOT READY", result.stdout)
        self.assertNotRegex(result.stdout, r"(?m)^\s*fail\s")
        return result.stdout

    def assert_blocked(self, name, *, make=False):
        result = self.doctor(make=make)
        if make:
            self.assertGreater(result.returncode, 0, result.stdout)
        else:
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        checks, verdict, fixes = result.stdout.partition("doctor: NOT READY")
        self.assertTrue(verdict, result.stdout + result.stderr)
        self.assertNotIn("doctor: READY", result.stdout)
        self.assertRegex(checks, rf"(?im)^\s*fail\s+{name}\b")
        action = r"(?:install|upgrade|set|update|select|provide|point|unset)"
        self.assertRegex(fixes, rf"(?im)^\s*-\s+(?=.*{name})(?=.*{action}).+")
        return checks, fixes

    def test_missing_kindex_blocks_startup(self):
        (self.bin / "kindex-lite").unlink()
        checks, _ = self.assert_blocked("kindex")
        self.assertIn("kindex-lite", checks)

    def test_complete_installation_is_ready(self):
        output = self.assert_ready()
        self.assertNotRegex(output, r"(?m)^\s*warn\s")
        self.assertRegex(output, r"(?m)^\s*ok\s+tmux\b")
        self.assertRegex(output, r"(?m)^\s*ok\s+kindex\b.*0\.48\.1")

    def version(self, value):
        self.tool("kin", f"kin {value}")
        self.tool("kindex-lite", f"kindex-lite {value}")

    def test_supported_versions_include_floor(self):
        for value in ("0.48.0", "0.49.0", "1.0.0"):
            with self.subTest(value=value):
                self.version(value)
                self.assertIn(value, self.assert_ready())

    def test_old_versions_need_upgrade(self):
        for value in ("0.47.99", "0.9.1", "0.0.0"):
            with self.subTest(value=value):
                self.version(value)
                checks, fixes = self.assert_blocked("kindex")
                self.assertIn(value, checks)
                self.assertIn("0.48", fixes)

    def test_conflicting_version_output_cannot_establish_readiness(self):
        for first, second in (("0.48.1", "0.47.9"), ("0.47.9", "0.48.1"),
                              ("0.48.1", "0.49.0")):
            for separator in (" ", "\n", " / "):
                with self.subTest(first=first, second=second, separator=separator):
                    self.tool("kin", f"kin {first}{separator}kin {second}")
                    self.assert_blocked("kindex")

    def test_unusable_version_probe_blocks_startup(self):
        for output, status in (("", 0), ("unknown", 0), ("kin 0.48.1", 2)):
            with self.subTest(output=output, status=status):
                self.tool("kin", output, status)
                self.assert_blocked("kindex")

    def test_missing_tmux_blocks_startup(self):
        (self.bin / "tmux").unlink()
        self.assert_blocked("tmux")

    def test_empty_selection_uses_path(self):
        self.env["FACTORY_TMUX"] = ""
        self.assert_ready()
        (self.bin / "tmux").unlink()
        self.assert_blocked("tmux")

    def test_explicit_selection_supersedes_path(self):
        (self.bin / "tmux").unlink()
        for selection in ("client", self.home / "custom client"):
            with self.subTest(selection=selection):
                self.tool(selection, "tmux 3.3a")
                self.env["FACTORY_TMUX"] = str(selection)
                self.assert_ready()

    def test_invalid_selection_never_falls_back_to_working_tmux(self):
        self.env["FACTORY_TMUX"] = str(self.home / "client")
        self.assert_blocked("tmux")
        for banner, status in (("other 3.4", 0), ("", 0), ("tmux 3.4", 1)):
            with self.subTest(banner=banner, status=status):
                self.tool(self.home / "client", banner, status)
                self.assert_blocked("tmux")

    def test_missing_optional_tools_warn_without_blocking(self):
        for name in ("timeout", "claude"):
            with self.subTest(name=name):
                (self.bin / name).unlink()
                self.assertRegex(self.assert_ready(), rf"(?m)^\s*warn\s+{name}\b")

    def test_make_propagates_doctor_failure(self):
        (self.bin / "tmux").unlink()
        self.assert_blocked("tmux", make=True)

    def test_non_executable_tmux_is_unusable(self):
        (self.bin / "tmux").chmod(0o644)
        self.assert_blocked("tmux")

    def test_both_blockers_get_separate_remedies(self):
        (self.bin / "tmux").unlink()
        (self.bin / "kindex-lite").unlink()
        checks, fixes = self.assert_blocked("tmux")
        self.assertRegex(checks, r"(?m)^\s*fail\s+kindex\b")
        remedies = [s.lower() for s in fixes.splitlines() if s.strip().startswith("-")]
        self.assertTrue(any("kindex" in s and "tmux" not in s for s in remedies), fixes)
        self.assertTrue(any("tmux" in s and "kindex" not in s for s in remedies), fixes)

    def test_doctor_does_not_recreate_missing_launcher(self):
        self.layout.launcher.unlink()
        result = self.doctor()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("doctor: NOT READY", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^\s*fail\s+launcher\b")

    def test_probe_timeouts_fail_closed_with_remedies(self):
        def timed_out(*args, **kwargs):
            raise subprocess.TimeoutExpired("version probe", 1)

        before = self.snapshot()
        checks = API["doctor"](self.layout, self.env["PATH"], probe=timed_out, env=self.env)
        output, ready = API["report"](checks)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(ready, output)
        self.assertIn("doctor: NOT READY", output)
        for name in ("tmux", "kindex"):
            with self.subTest(name=name):
                check, = [item for item in checks if item.name == name]
                self.assertEqual(check.status, "fail", output)
                self.assertRegex(check.detail.lower(), r"timeout|timed out")
                self.assertTrue(check.fix.strip())
                self.assertIn(check.fix, output.split("doctor: NOT READY")[1])
