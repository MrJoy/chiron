"""B4 contract tests from BASE-RECEIPT.md and the existing receipt chain contract."""

import hashlib
import json
import os
import shutil
import subprocess
import unittest
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

WRITER = Path(__file__).resolve().parents[1] / "harness" / "receipt.sh"


def row_hash(body):
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class WriterCase(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.repo = self.root / "work"
        self.repo.mkdir()
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "TMPDIR": str(self.root),
            "GIT_CONFIG_NOSYSTEM": "1",
        }

    def record(self, base, *command, code=0, output="", warning=False, cwd=None):
        env = dict(self.env)
        if base is not None:
            env["HARNESS_BASE_SHA"] = base
        cwd = cwd or self.repo
        folder = cwd / env.get("HARNESS_DIR", ".factory") / "receipts"
        chain = folder / "chain.jsonl"
        before = chain.read_bytes() if chain.exists() else b""
        result = subprocess.run(
            ["bash", str(WRITER), *command], cwd=cwd, env=env, capture_output=True, timeout=30
        )
        self.assertEqual(result.returncode, code, result.stderr)
        after = chain.read_bytes()
        self.assertTrue(after.startswith(before))
        (line,) = after[len(before) :].splitlines()
        row = json.loads(line)
        if before:
            self.assertEqual(row["prev_hash"], json.loads(before.splitlines()[-1])["hash"])
        self.assertEqual(row["hash"], row_hash({k: v for k, v in row.items() if k != "hash"}))
        self.assertEqual(row["exit"], code)
        self.assertEqual(result.stdout.splitlines(), [f"{row['id']} exit={code}".encode()])
        self.assertEqual((folder / f"{row['id']}.log").read_bytes(), output.encode())
        if warning:
            self.assertIn(b"base comparison failed", result.stderr)
        else:
            self.assertNotIn(b"base comparison failed", result.stderr)
        return row

    def unknown(self, row, head):
        self.assertEqual((row["head_sha"], row["git_head"]), (head, head))
        for key in (
            "base_sha", "changed_paths", "changed_paths_digest",
            "disturbed_surface_ids", "unmapped_paths", "surface_map_digest",
        ):
            self.assertIsNone(row[key], key)


class NoRepositoryCase(WriterCase):
    def setUp(self):
        super().setUp()
        self.env["GIT_CEILING_DIRECTORIES"] = str(self.root.resolve())

    def test_missing_head_and_omitted_base_are_quiet(self):
        self.unknown(self.record(None, "true"), "none")

    def test_unavailable_base_preserves_failure_and_combined_log(self):
        row = self.record(
            "d" * 40, "bash", "-c", 'echo "$1"; echo second >&2; exit 23',
            "fixture", "two words", code=23, output="two words\nsecond\n", warning=True,
        )
        self.unknown(row, "none")

    def test_historical_row_without_base_survives_append(self):
        folder = self.repo / ".factory/receipts"
        folder.mkdir(parents=True)
        old = {
            "id": "R-old", "prev_hash": "0" * 64, "git_head": "a" * 40, "exit": 0,
            "changed_paths": ["a", "b"],
            "changed_paths_digest": hashlib.sha256(b"a\nb").hexdigest(),
        }
        old["hash"] = row_hash(old)
        (folder / "chain.jsonl").write_text(json.dumps(old) + "\n")
        self.unknown(self.record(None, "true"), "none")


class ReceiptCase(WriterCase):
    """Two snapshots in an isolated Git repository distinguish base from starting HEAD."""

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, check=True,
            capture_output=True, text=True, timeout=15,
        ).stdout.strip()

    def setUp(self):
        super().setUp()
        self.env["HARNESS_DIR"] = str(self.root / "evidence")
        self.git("init", "-q")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.repo / ".gitignore").write_text("evidence/\n.factory/\n*.ignored\n")
        (self.repo / "fixed").write_text("start")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        (self.repo / "added").write_text("next")
        self.git("add", "added")
        self.git("commit", "-qm", "head")
        self.head = self.git("rev-parse", "HEAD")

    def known(self, row, base, paths):
        self.assertEqual(row["changed_paths"], paths)
        payload = b"".join(path.encode("utf-8") + b"\0" for path in paths)
        self.assertEqual(
            row["changed_paths_digest"].removeprefix("sha256:"),
            hashlib.sha256(payload).hexdigest(),
        )
        self.assertEqual(row["base_sha"], base)
        self.assertEqual((row["head_sha"], row["git_head"]), (self.head, self.head))

    def test_newline_name_and_two_names_have_distinct_nul_terminated_digests(self):
        single = self.repo / "a\nb"
        single.touch()
        first = self.record(self.head, "true")
        single.unlink()
        (self.repo / "b").touch()
        (self.repo / "a").touch()
        second = self.record(self.head, "true")
        self.assertNotEqual(first["changed_paths_digest"], second["changed_paths_digest"])
        self.known(first, self.head, ["a\nb"])
        self.known(second, self.head, ["a", "b"])

    def test_unstaged_deletion_and_edit_are_both_recorded(self):
        (self.repo / "fixed").unlink()
        (self.repo / "added").write_text("different content")
        self.known(self.record(self.head, "true"), self.head, ["added", "fixed"])

    def test_builtin_cannot_redirect_base_or_turn_clean_into_unknown(self):
        self.known(self.record(self.head, "export", f"HARNESS_BASE_SHA={self.base}"), self.head, [])

    def test_head_movement_does_not_relabel_run(self):
        row = self.record(self.base, "git", "checkout", "-q", "--detach", self.base)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.known(row, self.base, [])

    def test_subdirectory_command_reports_distinct_root_paths_after_failure(self):
        sub = self.repo / "sub"
        sub.mkdir()
        (self.repo / "外").touch()
        (self.repo / "skip.ignored").touch()
        self.git("rm", "--cached", "fixed")  # Both deleted in index and untracked.
        (self.repo / "staged").touch()
        self.git("add", "staged")
        row = self.record(
            self.base, "bash", "-c", "touch 'two words'; echo edit >> ../added; exit 7",
            code=7, cwd=sub,
        )
        self.known(row, self.base, ["added", "fixed", "staged", "sub/two words", "外"])

    def test_replacement_ref_cannot_hide_a_tracked_difference(self):
        self.git("replace", self.base, self.head)
        self.known(self.record(self.base, "true"), self.base, ["added"])

    def test_full_local_sha256_commit_is_a_known_base(self):
        self.repo = self.root / "wide"
        self.repo.mkdir()
        self.git("init", "-q", "--object-format=sha256")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("commit", "--allow-empty", "-qm", "wide")
        self.head = self.git("rev-parse", "HEAD")
        self.assertEqual(len(self.head), 64)
        self.known(self.record(self.head, "true"), self.head, [])

    def test_omission_retains_head_without_comparison_or_warning(self):
        self.unknown(self.record(None, "true"), self.head)

    def test_empty_symbolic_abbreviated_noncommit_and_missing_bases_warn(self):
        for value in (
            "", "HEAD", self.base[:12], self.base.upper(), self.base + "\n",
            self.git("rev-parse", "HEAD^{tree}"), self.git("rev-parse", "HEAD:fixed"),
            "f" * 40, "0" * 40, "f" * 64,
        ):
            with self.subTest(base=value):
                self.unknown(self.record(value, "false", code=1, warning=True), self.head)

    def test_failed_path_source_discards_partial_paths_and_mapping(self):
        # Fault injection at the Git CLI. Forward every other operation to real Git.
        mapping = self.root / "map.json"
        mapping.write_text('{"*":"fixture"}')
        self.env["HARNESS_SURFACE_MAP"] = str(mapping)
        (self.repo / "extra").touch()
        git = shutil.which("git", path=self.env["PATH"])
        self.assertIsNotNone(git)
        self.env["REAL_GIT"] = git
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        wrapper = self.root / "git"
        wrapper.write_text(
            "#!/bin/sh\n"
            'for arg do\n'
            '  if [ "$arg" = "$FAIL_SOURCE" ]; then\n'
            "    printf 'partial\\000'\n"
            "    exit 3\n"
            "  fi\n"
            "done\n"
            'exec "$REAL_GIT" "$@"\n'
        )
        wrapper.chmod(0o755)
        for source in ("diff", "ls-files"):
            with self.subTest(source=source):
                self.env["FAIL_SOURCE"] = source
                row = self.record(self.base, "bash", "-c", "exit 19", code=19, warning=True)
                self.unknown(row, self.head)


class DerivedText(str):
    def __deepcopy__(self, memo):
        raise AssertionError("comparison must not copy current fields")


class FreshnessCase(unittest.TestCase):
    def setUp(self):
        from harness.base_receipt import BaseReceipt, freshness

        self.record = BaseReceipt
        self.compare = freshness
        self.saved = {
            "base": "a" * 40,
            "head": "b" * 40,
            "tested_tree": "c" * 40,
            "command": "run checks",
            "count": 12,
            "exit_code": 0,
        }
        self.current = BaseReceipt("a" * 40, "b" * 40, "c" * 40, "run checks", 12, 0)

    def test_exact_match_including_failed_or_empty_runs_is_fresh(self):
        self.assertEqual(asdict(self.current), self.saved)
        self.assertEqual(self.compare(self.saved, self.current), "fresh")
        for size in (40, 64):
            with self.subTest(size=size):
                saved = dict(
                    self.saved, base="1" * size, head="2" * size, tested_tree="3" * size,
                    count=0, exit_code=-9,
                )
                current = self.record("1" * size, "2" * size, "3" * size, "run checks", 0, -9)
                self.assertEqual(self.compare(saved, current), "fresh")

    def test_each_independent_change_is_stale_even_at_fixed_head(self):
        changes = {
            "base": "d" * 40, "head": "e" * 40, "tested_tree": "f" * 40,
            "command": "run checks ", "count": 13, "exit_code": 1,
        }
        for key, value in changes.items():
            with self.subTest(key=key):
                changed = {**self.saved, key: value}
                self.assertEqual(self.compare(self.saved, self.record(**changed)), "stale")
                self.assertEqual(self.compare(changed, self.current), "stale")

    def test_incomplete_or_nonplain_inputs_are_unknown(self):
        class DerivedReceipt(self.record):
            pass

        class DerivedDict(dict):
            pass

        for key in self.saved:
            with self.subTest(missing=key):
                partial = self.saved.copy()
                del partial[key]
                self.assertEqual(self.compare(partial, self.current), "unknown")
        for saved in (
            None, self.current, DerivedDict(self.saved), dict(self.saved, extra=1),
            {DerivedText(k): v for k, v in self.saved.items()},
        ):
            self.assertEqual(self.compare(saved, self.current), "unknown")
        for current in (None, self.saved, DerivedReceipt(**self.saved)):
            self.assertEqual(self.compare(self.saved, current), "unknown")

    def test_invalid_values_on_either_side_override_valid_differences(self):
        ids = ("0" * 40, "A" * 40, "g" * 40, "a" * 39, "a" * 41, "a" * 64, "a" * 40 + "\n")
        invalid = {
            "base": ids, "head": ids, "tested_tree": ids,
            "command": ("", " \t\n", 1),
            "count": (-1, True, 12.0, "12"),
            "exit_code": (False, 0.0, "0"),
        }
        for key, values in invalid.items():
            for value in (*values, None, DerivedText(str(self.saved[key]))):
                with self.subTest(key=key, value=value):
                    bad = {**self.saved, key: value}
                    self.assertEqual(self.compare(bad, self.current), "unknown")
                    self.assertEqual(self.compare(self.saved, self.record(**bad)), "unknown")
                    different = dict(self.saved, base="d" * 40, command="other")
                    self.assertEqual(self.compare(different, self.record(**bad)), "unknown")
