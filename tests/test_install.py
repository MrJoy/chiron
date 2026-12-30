"""P1. Doctor must identify launch blockers without repairing the caller's files."""

import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.install import (
    COMMANDS,
    Layout,
    _require_kindex,
    _require_tmux,
    doctor,
    install,
    render_loader,
    report,
    uninstall,
)

ROOT = Path(__file__).resolve().parents[1]


def executable(path, body):
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


class InstallerFixture(unittest.TestCase):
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
        self.layout = Layout(self.home, venv, self.bin, commands)
        for _, source in COMMANDS:
            prompt = self.home / source
            prompt.parent.mkdir(exist_ok=True)
            prompt.write_text("Fixture prompt.\n")
        for tool in ("git", "claude", "codex", "timeout"):
            executable(self.bin / tool, "exit 0")
        executable(self.bin / "tmux", 'test "$*" = -V || exit 2; echo "tmux 3.4"')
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
        self.assertFalse(any(line.split()[:1] == ["fail"] for line in result.stdout.splitlines()))
        reported = {
            line.split()[1] for line in result.stdout.splitlines() if line.split()[:1] == ["warn"]
        }
        self.assertEqual(reported, set(warnings), result.stdout)
        return result.stdout


class DoctorTests(InstallerFixture):
    def setUp(self):
        super().setUp()
        install(self.layout)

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
        detail = failures[0][2].lower()
        self.assertRegex(detail, r"\b(?:install|reinstall|upgrade|set factory_\w+)\b")
        fixes = result.stdout.split("doctor: NOT READY", 1)[1].lower()
        self.assertIn("  - ", fixes)
        self.assertIn(tool, fixes)
        self.assertRegex(fixes, r"\b(?:install|reinstall|upgrade|set factory_\w+)\b")
        return detail

    def test_missing_kindex_blocks_launch(self):
        (self.bin / "kindex-lite").unlink()
        self.blocked("kindex")

    def test_minimum_version_ready(self):
        report = self.ready()
        statuses = [line.split()[:2] for line in report.splitlines()]
        for name in ("kindex", "tmux"):
            self.assertIn(["ok", name], statuses, report)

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
        executable(self.bin / "kin", 'echo "kin 0.49.0 (Kindex)"')
        executable(tools / "kin", 'echo "kin 0.47.99 (Kindex)"')
        self.blocked("kindex")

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
        executable(self.bin / "tmux", 'echo "tmux 3.4"')
        executable(selected, 'if [ "$*" = -V ]; then exit 9; fi')
        self.blocked("tmux")

    def test_optional_tools_warn_without_blocking(self):
        for name in ("timeout", "claude"):
            with self.subTest(name=name):
                path = self.bin / name
                path.unlink()
                try:
                    self.ready(warnings=(name,))
                finally:
                    executable(path, "exit 0")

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
        for binary, check in (("tmux", "tmux"), ("kindex-lite", "kindex")):
            with self.subTest(binary=binary):
                hidden = (self.bin / binary).rename(self.home / binary)
                try:
                    self.blocked(check, make=True)
                finally:
                    hidden.rename(self.bin / binary)

    def test_tmux_version_failure_blocks_launch(self):
        executable(self.bin / "tmux", 'if [ "$*" = -V ]; then exit 9; fi')
        self.blocked("tmux")

    def test_unusable_tmux_override_blocks_even_with_working_default(self):
        client = self.home / "client"
        client.write_text(f"#!{self.home}/absent\nexit 0\n")
        client.chmod(0o755)
        self.env["FACTORY_TMUX"] = str(client)
        self.blocked("tmux")

    def test_version_belongs_to_kindex(self):
        for banner in (
            "runtime 3.12.0\nkin 0.47.99 (Kindex)",
            "kin 0.47.99 (Kindex) built with runtime 3.12.0",
            "runtime 3.12.0",
            "kin 0.49.0\nkin 0.47.99",
        ):
            with self.subTest(banner=banner):
                executable(self.bin / "kin", f"echo '{banner}'")
                self.blocked("kindex")

    def test_labeled_newer_version_after_old_dependency(self):
        executable(self.bin / "kin", "echo 'runtime 0.1.0\nkin 0.49.0 (Kindex)'")
        self.blocked("kindex")

    def test_invalid_version_bytes_have_a_remedy(self):
        executable(self.bin / "kin", r"printf 'kin 0.49.0\377\n'")
        detail = self.blocked("kindex")
        self.assertRegex(detail, r"utf-?8|decod|invalid|unreadable")

    def test_wrong_tmux_client(self):
        (self.bin / "tmux").unlink()
        self.env["FACTORY_TMUX"] = "python3"
        self.blocked("tmux")

    def test_invalid_probe_timeout(self):
        for value in ("", "1.5", "0", "-1", "2147484", "9" * 400):
            with self.subTest(value=value):
                self.env["FACTORY_DOCTOR_TIMEOUT_SECONDS"] = value
                result = self.doctor()
                self.assertEqual(result.returncode, 1, result)
                self.assertIn("doctor: NOT READY", result.stdout)
                self.assertIn("unset FACTORY_DOCTOR_TIMEOUT_SECONDS", result.stdout)

    def test_generated_version_banners(self):
        for minor in range(100):
            for patch in (0, 1, 99):
                version = f"0.{minor}.{patch}"
                banner = f"kin {version} (Kindex)".encode()
                if minor < 48:
                    with self.assertRaises(ValueError):
                        _require_kindex(banner)
                else:
                    self.assertEqual(_require_kindex(banner), version)
                with self.assertRaises(ValueError):
                    _require_kindex(b"runtime 0.1.0\n" + banner)
                with self.assertRaises(ValueError):
                    _require_tmux(banner)
                _require_tmux(f"tmux {minor}.{patch}a".encode())
        for byte in range(256):
            for parse in (_require_kindex, _require_tmux):
                with self.assertRaises(ValueError):
                    parse(bytes([byte]) + b"\x00")

    def test_probe_deadlines(self):
        # Supply the subprocess timeout at the probe boundary without waiting on a clock.
        self.env["FACTORY_DOCTOR_TIMEOUT_SECONDS"] = "1"
        for binary, check in (("kin", "kindex"), ("kindex-lite", "kindex"), ("tmux", "tmux")):
            with self.subTest(binary=binary):
                def expire(path, option, timeout, target=binary):
                    if Path(path).name == target:
                        self.assertEqual(timeout, 1)
                        raise subprocess.TimeoutExpired([path, option], timeout)
                    return {"--version": b"kin 0.49.0", "--help": b"", "-V": b"tmux 3.4"}[option]

                before = self.snapshot()
                checks = doctor(self.layout, self.env["PATH"], probe=expire, env=self.env)
                self.assertEqual(before, self.snapshot())
                output, ready = report(checks)
                self.assertFalse(ready, output)
                self.assertIn("doctor: NOT READY", output)
                self.assertEqual([c.name for c in checks if c.status == "fail"], [check])
                self.assertIn("timed out", output)
                self.assertIn("install", output.lower())


class InstallerRegressionTests(InstallerFixture):
    """Preserve the pre-P1 file ownership, launcher and profile contracts."""

    def test_install_then_doctor_is_ready_without_signer(self):
        install(self.layout)
        self.ready()
        for name, source in COMMANDS:
            self.assertIn(str(self.home / source), self.layout.loader(name).read_text())

    def test_launcher_forwards_arguments_and_only_explicit_signer(self):
        executable(self.layout.venv / "bin/factory", 'echo "$FACTORY_TESSERA_BIN|$*"')
        install(self.layout)
        for signer in ("", "/explicit/tessera"):
            with self.subTest(signer=signer):
                env = {"PATH": str(self.bin)}
                if signer:
                    env["FACTORY_TESSERA_BIN"] = signer
                result = subprocess.run(
                    [self.layout.launcher, "status"], cwd=self.home, env=env,
                    capture_output=True, text=True, check=True, timeout=5,
                )
                self.assertEqual(result.stdout, f"{signer}|status\n")

    def test_install_is_idempotent(self):
        install(self.layout)
        before = self.snapshot()
        changes = list(install(self.layout))
        self.assertTrue(changes)
        self.assertTrue(all(line.startswith("same") for line in changes))
        self.assertEqual(before, self.snapshot())

    def test_existing_and_edited_files_survive_install_and_uninstall(self):
        original = self.layout.loader("validate")
        edited = self.layout.loader("test")
        custom = "# /validate — mine\n\nRead somewhere else.\n"
        original.write_text(custom)
        install(self.layout)
        self.assertEqual(original.read_text(), custom)
        modified = edited.read_text() + "- custom binding\n"
        edited.write_text(modified)
        install(self.layout)
        self.assertEqual(edited.read_text(), modified)
        uninstall(self.layout)
        self.assertEqual(original.read_text(), custom)
        self.assertEqual(edited.read_text(), modified)
        self.assertFalse(self.layout.loader("engineer").exists())
        self.assertFalse(self.layout.launcher.exists())

    def failure_report(self):
        result = self.doctor()
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("doctor: NOT READY", result.stdout)
        return {
            line.split()[1]: line for line in result.stdout.splitlines()
            if line.split()[:1] == ["fail"]
        }, result.stdout

    def test_doctor_names_each_missing_piece(self):
        failures, report = self.failure_report()
        self.assertTrue({"launcher", "/validate", "/review"} <= failures.keys(), report)
        self.assertNotIn("tessera", failures)
        self.assertIn("make install", report)

    def test_launcher_off_path_or_shadowed(self):
        install(self.layout)
        alternate = self.home / "alternate"
        alternate.mkdir()
        for tool in self.bin.iterdir():
            if tool.name != "factory":
                (alternate / tool.name).symlink_to(tool)
        self.env["PATH"] = str(alternate)
        failures, report = self.failure_report()
        self.assertIn("PATH", failures)
        self.assertIn(f'export PATH="{self.bin}:$PATH"', report)
        executable(alternate / "factory", "exit 0")
        self.env["PATH"] += os.pathsep + str(self.bin)
        self.assertIn("PATH", self.failure_report()[0])

    def test_loader_prefers_seat_home_and_has_checkout_fallback(self):
        install(self.layout)
        instruction = self.layout.loader("validate").read_text().split("\n\n")[1]
        self.assertTrue(instruction.startswith("Read `$FACTORY_HOME/prompts/validate.md`"))
        self.assertIn("`FACTORY_HOME` environment variable is set", instruction)
        self.assertIn(f"otherwise `$FACTORY_HOME` =\n`{self.home}`", instruction)

    def test_install_repoints_stale_loader(self):
        install(self.layout)
        other = Layout(self.home / "other", self.layout.venv, self.bin, self.layout.commands_dir)
        (other.root / "prompts").mkdir(parents=True)
        (other.root / "prompts/build.md").write_text("Other prompt.\n")
        self.layout.loader("build").write_text(render_loader(other, "build", "prompts/build.md"))
        self.assertIn("/build", self.failure_report()[0])
        install(self.layout)
        self.ready()

    def test_make_doctor_judges_caller_path(self):
        install(self.layout)
        executable(self.layout.venv / "bin/factory", "exit 1")
        report = self.ready(make=True)
        self.assertIn(["ok", "PATH"], [line.split()[:2] for line in report.splitlines()])

    def test_gtimeout_satisfies_optional_timeout(self):
        install(self.layout)
        (self.bin / "timeout").rename(self.bin / "gtimeout")
        report = self.ready()
        self.assertIn(["ok", "timeout"], [line.split()[:2] for line in report.splitlines()])

    def test_make_profile_commands_directory(self):
        default = self.home / ".claude/commands"
        profile = self.home / "profile"
        explicit = self.home / "explicit"
        for variables, expected in (
            ({}, default),
            ({"CLAUDE_CONFIG_DIR": ""}, default),
            ({"CLAUDE_CONFIG_DIR": str(profile)}, profile / "commands"),
            ({"CLAUDE_CONFIG_DIR": str(profile), "CLAUDE_COMMANDS_DIR": str(explicit)}, explicit),
        ):
            for target in ("install", "doctor", "uninstall"):
                with self.subTest(target=target, variables=variables):
                    result = subprocess.run(
                        [shutil.which("make") or "make", "-n", target],
                        cwd=self.home, env=self.env | variables,
                        capture_output=True, text=True, check=True, timeout=5,
                    )
                    self.assertIn(f'--commands-dir "{expected}"', result.stdout)
