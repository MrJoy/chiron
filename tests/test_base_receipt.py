"""B4 evidence must describe the revisions at command entry, even on failure."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "harness" / "receipt.sh"


def unpack_object(repo, kind, data):
    """Load a fixed Git fixture without committing or depending on checkout history."""
    raw = f"{kind} {len(data)}\0".encode() + data
    oid = hashlib.sha1(raw).hexdigest()
    path = repo / ".git" / "objects" / oid[:2] / oid[2:]
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(zlib.compress(raw))
    return oid


def revisions(repo):
    identity = b"fixture <fixture@example.invalid> 1000000000 +0000\n"
    metadata = b"author " + identity + b"committer " + identity + b"\nfixture\n"
    empty = unpack_object(repo, "tree", b"")
    base = unpack_object(repo, "commit", f"tree {empty}\n".encode() + metadata)
    blob = bytes.fromhex(unpack_object(repo, "blob", b"sample\n"))
    tree = unpack_object(repo, "tree", b"100644 a file\0" + blob + b"100644 z\0" + blob)
    head = unpack_object(repo, "commit", f"tree {tree}\nparent {base}\n".encode() + metadata)
    return base, head, tree


class TestReceipt(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.env = {"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "-q")
        # Receipt output is outside the candidate paths in both harness layouts.
        exclude = self.repo / ".git/info/exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text("/.factory/receipts/\n/sample evidence/receipts/\n")
        self.base, self.head, self.tree = revisions(self.repo)
        self.git("reset", "--hard", self.head)

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True,
            timeout=10,
        )

    def record(self, base, code, *, warning=False, move=False, custom=False):
        env = dict(self.env)
        if base is not None:
            env["HARNESS_BASE_SHA"] = base
        if custom:
            env["HARNESS_DIR"] = "sample evidence"
        directory = self.repo / env.get("HARNESS_DIR", ".factory") / "receipts"
        chain = directory / "chain.jsonl"
        before = chain.read_bytes() if chain.exists() else b""
        command = 'printf "%s\\n" "$1"; printf "diagnostic\\n" >&2; exit "$2"'
        if move:
            command = 'git reset --hard -q "$3" || exit 92; ' + command
        message = f"sample output {code}"
        result = subprocess.run(
            ["bash", str(SCRIPT), "bash", "-c", command, "_", message, str(code), self.base],
            cwd=self.repo, env=env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn("diagnostic", result.stderr)
        # The macOS sandbox can emit a Python launcher warning before the script runs.
        diagnostics = [
            line for line in result.stderr.splitlines()
            if not line.startswith("python3: warning: confstr() failed with code 5: ")
        ]
        self.assertEqual(any("warn" in line.lower() for line in diagnostics), warning, diagnostics)
        after = chain.read_bytes()
        self.assertTrue(after.startswith(before))
        [line] = after[len(before):].splitlines()
        row = json.loads(line)
        self.assertEqual(result.stdout.strip(), f"{row['id']} exit={code}")
        self.assertEqual(row["exit"], code)
        self.assertEqual(row["git_head"], self.head)
        self.assertIn(message, row["cmd"])
        log = directory / (row["id"] + ".log")
        self.assertEqual(log.read_bytes(), f"{message}\ndiagnostic\n".encode())
        self.assertEqual(row["log_digest"], hashlib.sha256(log.read_bytes()).hexdigest())
        previous = json.loads(before.splitlines()[-1]) if before else None
        self.assertEqual(row["prev_hash"], previous["hash"] if previous else "0" * 64)
        payload = {key: value for key, value in row.items() if key != "hash"}
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(row["hash"], hashlib.sha256(encoded).hexdigest())
        return row

    def assert_unavailable(self, row):
        self.assertEqual(row["git_head"], self.head)
        for key in ("base_sha", "changed_paths", "changed_paths_digest"):
            self.assertIn(key, row)
            self.assertIsNone(row[key], key)

    def test_unset_base_is_quiet_and_preserves_failure(self):
        self.assert_unavailable(self.record(None, 17))

    def test_invalid_empty_and_unavailable_bases_warn(self):
        for base in ("", "not-a-commit", "f" * 40):
            with self.subTest(base=base):
                self.assert_unavailable(self.record(base, 0, warning=True))

    def test_missing_tree_prevents_comparison_and_warns(self):
        # Use the commit with the missing tree as the diff base.
        (self.repo / ".git" / "objects" / self.tree[:2] / self.tree[2:]).unlink()
        self.assert_unavailable(self.record(self.head, 19, warning=True))

    def test_moving_head_during_command_does_not_relabel_evidence(self):
        row = self.record(self.base, 0, move=True)
        self.assertEqual(row["base_sha"], self.base)
        self.assertEqual(row["git_head"], self.head)
        self.assertEqual(self.git("rev-parse", "HEAD").stdout.decode().strip(), self.base)
        self.assertEqual(row["changed_paths"], [])
        self.assertEqual(row["changed_paths_digest"], hashlib.sha256(b"").hexdigest())


class TestFreshness(unittest.TestCase):
    """Each supplied field independently determines whether evidence can be reused."""

    def setUp(self):
        from inspect import signature

        from harness.base_receipt import BaseReceipt, freshness

        self.current = BaseReceipt
        self.freshness = freshness
        self.saved = {
            "base": "1" * 40,
            "head": "2" * 40,
            "tested_tree": "3" * 40,
            "command": "check sample",
            "count": 5,
            "exit_code": 0,
        }
        self.assertEqual(set(signature(BaseReceipt).parameters), set(self.saved))

    def test_matching_nonzero_exit_is_as_fresh_as_zero(self):
        for code in (0, 23):
            with self.subTest(code=code):
                saved = {**self.saved, "exit_code": code}
                self.assertEqual(self.freshness(saved, self.current(**saved)), "fresh")

    def test_each_valid_difference_alone_is_stale_in_either_direction(self):
        alternatives = {
            "base": "4" * 40,
            "head": "5" * 40,
            "tested_tree": "6" * 40,
            "command": "check other",
            "count": 9,
            "exit_code": 23,
        }
        for name in self.saved:
            with self.subTest(field=name):
                changed = {**self.saved, name: alternatives[name]}
                self.assertEqual(self.freshness(self.saved, self.current(**changed)), "stale")
                self.assertEqual(self.freshness(changed, self.current(**self.saved)), "stale")

    def test_absent_saved_fields_are_unknown(self):
        for name in self.saved:
            with self.subTest(field=name):
                partial = self.saved.copy()
                del partial[name]
                self.assertEqual(self.freshness(partial, self.current(**self.saved)), "unknown")

    def test_missing_or_malformed_fields_cannot_be_fresh_or_stale(self):
        for name in self.saved:
            wrong_type = "0" if name in ("count", "exit_code") else 42
            for bad in (None, "", False, wrong_type, [], {}):
                invalid = {**self.saved, name: bad}
                for side, saved, current in (
                    ("saved", invalid, self.saved),
                    ("current", self.saved, invalid),
                    ("both", invalid, invalid),
                ):
                    with self.subTest(field=name, value=bad, side=side):
                        self.assertEqual(self.freshness(saved, self.current(**current)), "unknown")
