"""B4 public writer contract. Synthetic Git history makes either wrong revision visible."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HARNESS = Path(__file__).resolve().parents[1] / "harness"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def row_hash(row):
    body = {key: value for key, value in row.items() if key != "hash"}
    return digest(json.dumps(body, sort_keys=True, separators=(",", ":")).encode())


class Repository(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.repo = self.home / "repo"
        self.repo.mkdir()
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "TMPDIR": str(self.home),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        self.git("init", "-q")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.base = self.revision("stable")
        self.middle = self.revision("first")
        self.head = self.revision("second")

    def invoke(self, *args, **settings):
        return subprocess.run(
            args, cwd=self.repo, env={**self.env, **settings}, capture_output=True,
            text=True, timeout=30,
        )

    def git(self, *args):
        result = self.invoke("git", *args)
        result.check_returncode()
        return result.stdout.strip()

    def revision(self, name):
        (self.repo / name).write_text(name)
        self.git("add", name)
        self.git("commit", "-qm", name)
        return self.git("rev-parse", "HEAD")


class TestReceipt(Repository):
    def write(self, base, *command, status=0, output="", default=False):
        directory = self.repo / ".factory" if default else self.home / "evidence"
        settings = {} if default else {"HARNESS_DIR": str(directory)}
        if base is not None:
            settings["HARNESS_BASE_SHA"] = base
        chain = directory / "receipts" / "chain.jsonl"
        before = chain.read_bytes() if chain.exists() else b""
        result = self.invoke("bash", HARNESS / "receipt.sh", *command, **settings)
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertTrue(chain.is_file(), f"missing receipt after {command!r}")
        after = chain.read_bytes()
        self.assertTrue(after.startswith(before), "existing evidence rewritten")
        (line,) = after[len(before):].splitlines()
        row = json.loads(line)
        previous = json.loads(before.splitlines()[-1])["hash"] if before else "0" * 64
        self.assertEqual(row["prev_hash"], previous)
        self.assertEqual(row["hash"], row_hash(row))
        self.assertTrue(row["id"])
        self.assertEqual(result.stdout.split(), [row["id"], f"exit={status}"])
        self.assertEqual(row["exit"], status)
        self.assertEqual(row["git_head"], self.head)
        self.assertEqual(row["cmd"], " ".join(command))
        log = chain.parent / (row["id"] + ".log")
        self.assertEqual(self.repo / row["log"], log)
        self.assertEqual(log.read_bytes(), output.encode())
        self.assertEqual(row["log_digest"], digest(output.encode()))
        return row

    def assert_base(self, row, expected):
        # B4 names the environment input but leaves the JSON spelling open.
        keys = [key for key in ("base_sha", "git_base", "git_base_sha") if key in row]
        self.assertTrue(keys, "receipt omits the captured base")
        for key in keys:
            self.assertEqual(row[key], expected)

    def test_export_cannot_redirect_diff_or_rewrite_base(self):
        """Regression A5. The substitute head would erase both committed paths."""
        row = self.write(self.base, "export", f"HARNESS_BASE_SHA={self.head}")
        self.assertEqual(row["changed_paths"], ["first", "second"])
        self.assert_base(row, self.base)

    def test_exit_builtin_cannot_bypass_receipt(self):
        row = self.write(self.middle, "exit", "23", status=23)
        self.assertEqual(row["changed_paths"], ["second"])
        self.assert_base(row, self.middle)

    def test_head_is_pinned_before_checkout(self):
        row = self.write(self.base, "git", "checkout", "-q", "--detach", self.middle)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.middle)
        self.assert_base(row, self.base)

    def test_diff_includes_command_edits_and_original_committed_delta(self):
        row = self.write(
            self.middle, "bash", "-c",
            "echo edit >>stable; echo out; echo err >&2; exit 17",
            status=17, output="out\nerr\n",
        )
        self.assertEqual(row["changed_paths"], ["second", "stable"])
        self.assert_base(row, self.middle)

    def test_missing_or_malformed_base_is_explicit_null(self):
        for base in (None, "", self.base[:-1], self.base + "0", "g" * 40, "HEAD"):
            with self.subTest(base=base):
                row = self.write(base, "true")
                self.assert_base(row, None)

    def test_export_cannot_supply_a_missing_base(self):
        row = self.write(None, "export", f"HARNESS_BASE_SHA={self.head}")
        self.assert_base(row, None)

    def test_default_directory_and_success_log(self):
        self.write(self.base, "echo", "sample", output="sample\n", default=True)

    def test_append_preserves_pre_revision_chain_and_log(self):
        """W15. A legacy row has no base key, even after appending new evidence."""
        folder = self.home / "evidence" / "receipts"
        folder.mkdir(parents=True)
        log = folder / "R-old.log"
        log.write_bytes(b"old\n")
        legacy = {
            "id": "R-old", "cmd": "echo old", "exit": 0, "git_head": self.middle,
            "log": str(log), "log_digest": digest(b"old\n"), "prev_hash": "0" * 64,
            "dirty_digest": digest(b""), "test_count": None, "pass_count": None,
            "ts": "2024-01-01T00:00:00Z", "changed_paths": [],
            "changed_paths_digest": digest(b""), "surface_map_digest": None,
            "disturbed_surface_ids": None, "unmapped_paths": None,
        }
        legacy["hash"] = row_hash(legacy)
        (folder / "chain.jsonl").write_text(json.dumps(legacy) + "\n")
        row = self.write(self.base, "echo", "new", output="new\n")
        self.assertNotEqual(row["id"], legacy["id"])
        self.assertEqual(log.read_bytes(), b"old\n")
        self.assert_base(row, self.base)


def test_startup_preflight_failure_preserves_task_and_allows_retry():
    """Keep the CI startup selector. Exercise refusal and a safe dry-run retry."""
    case = Repository()
    try:
        case.setUp()
        task = case.home / "input.md"
        content = b"Count the rows in the sample.\n"
        task.write_bytes(content)
        runs = case.home / "runs"
        cli = (sys.executable, HARNESS / "run_record.py")
        record = ("--runs", runs, "--run", "sample")
        created = case.invoke(*cli, "create", *record, "--repo", case.repo, "--task-file", task)
        case.assertEqual(created.returncode, 0, created.stderr)
        task.unlink()
        refused = case.invoke(*cli, "start", *record, FACTORY_HOST_CAPACITY="invalid")
        case.assertEqual(refused.returncode, 70, refused.stderr)
        case.assertEqual(json.loads(refused.stderr)["status"], "refused")
        pinned = [
            path for path in (runs / "sample").rglob("*")
            if path.is_file() and path.read_bytes() == content
        ]
        case.assertTrue(pinned, "lost the pinned task")
        retry = case.invoke(*cli, "start", *record, FACTORY_HOST_CAPACITY="shadow")
        case.assertIn(retry.returncode, (70, 75), retry.stderr)
        decision = json.loads(retry.stderr)
        case.assertFalse(decision["launched"])
        case.assertNotEqual(decision["reason"], json.loads(refused.stderr)["reason"])
        case.assertEqual(pinned[0].read_bytes(), content)
    finally:
        case.doCleanups()
