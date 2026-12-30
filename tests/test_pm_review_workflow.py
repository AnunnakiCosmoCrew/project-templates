"""The `pm review` reusable workflow (.github/workflows/pm-review.yml): its step is run with a stand-in
`gh`. Standard library only."""
import json
import os
import pathlib
import subprocess
import tempfile
import textwrap
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
TEMPLATE = (ROOT / ".github" / "workflows" / "pm-review.yml").read_text(encoding="utf-8")
SCRIPT = textwrap.dedent(TEMPLATE.split("run: |\n", 1)[1])
HEAD, OLD, BASE = "a" * 40, "b" * 40, "c" * 40
MERGE, CHANGES, YES = "<!-- pm-review: merge -->", "<!-- pm-review: changes -->", "<!-- founder-yes: merge -->"
CODE = {"status": "modified", "filename": "src/App.java", "sha": "1"}
MIGRATION = {"status": "added", "filename": "src/main/resources/db/migration/V9__x.sql", "sha": "2"}
FAKE_GH = """#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
data = json.load(open(os.environ["FAKE_DATA"]))
path = next(a for a in args if a.startswith("repos/")).split("?")[0]
if "POST" in args:
    fields = dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "-f")
    open(os.environ["FAKE_LOG"], "a").write(json.dumps({"path": path, **fields}) + "\\n")
    sys.exit(0)
if path not in data:
    sys.exit("gh: HTTP 500 " + path)
out = subprocess.run(["jq", "-rc", args[args.index("--jq") + 1]], input=json.dumps(data[path]), text=True)
sys.exit(out.returncode)
"""


def review(body, sha=HEAD, at="2026-12-30T10:00:00Z", login="mertyertugrul"):
    return {"user": {"login": login}, "commit_id": sha, "submitted_at": at, "body": body}


class PmReview(unittest.TestCase):
    def gate(self, reviews=(), files=(CODE,), then=None, queue="", drop=None):
        """(state, description, sha) of the status written, or None; `then` = the files at OLD."""
        data = {"repos/o/r/pulls/7": {"head": {"sha": HEAD}, "base": {"sha": BASE}},
                "repos/o/r/pulls/7/reviews": list(reviews), "repos/o/r/pulls/7/files": list(files)}
        if then is not None:
            data[f"repos/o/r/compare/{BASE}...{OLD}"] = {"files": list(then)}
        data.pop(drop, None)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            (tmp / "gh").write_text(FAKE_GH)
            (tmp / "gh").chmod(0o755)
            (tmp / "data.json").write_text(json.dumps(data))
            env = {"PATH": f"{tmp}:{os.environ['PATH']}", "FAKE_DATA": str(tmp / "data.json"),
                   "FAKE_LOG": str(tmp / "log"), "REPO": "o/r", "PR": "" if queue else "7",
                   "QUEUE_SHA": queue, "REVIEWER": "mertyertugrul", "RUN_URL": "https://x"}
            self.result = subprocess.run(["bash", "-c", SCRIPT], env=env, capture_output=True, text=True)
            if not (tmp / "log").exists():
                return None
            (line,) = (tmp / "log").read_text().splitlines()
        sent = json.loads(line)
        self.assertEqual(sent["context"], "pm review")
        self.assertLessEqual(len(sent["description"]), 140)
        return sent["state"], sent["description"], sent["path"].rsplit("/", 1)[1]

    def test_no_verdict_waits(self):
        self.assertEqual(self.gate()[0], "pending")

    def test_a_merge_verdict_on_this_head_passes(self):
        self.assertEqual(self.gate([review("Reviewed, merge.\n" + MERGE)]), ("success", "reviewed", HEAD))

    def test_a_verdict_on_an_older_commit_does_not_count(self):
        self.assertEqual(self.gate([review(MERGE, sha=OLD)])[0], "pending")

    def test_only_the_reviewers_login_counts(self):
        self.assertEqual(self.gate([review(MERGE, login="luvita-agents")])[0], "pending")

    def test_words_without_the_marker_do_not_count(self):
        self.assertEqual(self.gate([review("Reviewed, merge.")])[0], "pending")

    def test_the_newest_verdict_wins(self):
        early, late = "2026-12-30T10:00:00Z", "2026-12-30T11:00:00Z"
        self.assertEqual(self.gate([review(MERGE, at=late), review(CHANGES, at=early)])[0], "success")
        self.assertEqual(self.gate([review(MERGE, at=early), review(CHANGES, at=late)])[0], "failure")

    def test_an_answer_in_a_thread_after_the_verdict_changes_nothing(self):
        self.assertEqual(self.gate([review(MERGE), review("", at="2026-12-30T12:00:00Z")])[0], "success")

    def test_a_migration_waits_for_the_founders_yes(self):
        state, why, _ = self.gate([review(MERGE)], [CODE, MIGRATION])
        self.assertEqual(state, "pending")
        self.assertIn("founder's own yes", why)

    def test_a_migration_with_the_yes_passes(self):
        self.assertEqual(self.gate([review(MERGE), review(YES)], [MIGRATION])[0], "success")

    def test_the_yes_alone_is_not_a_review(self):
        self.assertEqual(self.gate([review(YES)], [MIGRATION])[0], "pending")

    def test_the_yes_holds_while_the_migration_is_unchanged(self):
        said = [review(YES, sha=OLD), review(MERGE)]
        self.assertEqual(self.gate(said, [CODE, MIGRATION], then=[MIGRATION])[0], "success")
        self.assertEqual(self.gate(said, [MIGRATION], then=[{**MIGRATION, "sha": "9"}])[0], "pending")
        self.assertEqual(self.gate(said, [MIGRATION], then=[CODE])[0], "pending")

    def test_a_yes_on_a_commit_that_cannot_be_read_does_not_count(self):
        self.assertEqual(self.gate([review(YES, sha=OLD), review(MERGE)], [MIGRATION])[0], "pending")

    def test_a_migration_moved_out_of_its_folder_still_counts(self):
        moved = {"status": "renamed", "filename": "old.sql", "previous_filename": MIGRATION["filename"], "sha": "2"}
        self.assertEqual(self.gate([review(MERGE)], [moved])[0], "pending")

    def test_a_class_named_after_migrations_is_not_one(self):
        self.assertEqual(self.gate([review(MERGE)], [{**CODE, "filename": "src/SchemaMigrationsTest.java"}])[0],
                         "success")

    def test_the_merge_queues_commit_passes_without_reading_anything(self):
        self.assertEqual(self.gate(queue=OLD), ("success", "reviewed before it was queued", OLD))

    def test_a_failed_read_writes_no_status_and_is_red(self):
        for path in ("repos/o/r/pulls/7", "repos/o/r/pulls/7/reviews", "repos/o/r/pulls/7/files"):
            self.assertIsNone(self.gate([review(MERGE)], drop=path), path)
            self.assertNotEqual(self.result.returncode, 0, path)

    def test_it_never_checks_out_code(self):
        self.assertNotRegex(TEMPLATE, r"(?m)^\s*(- )?uses:")
        self.assertIn("on:\n  workflow_call:\n", TEMPLATE)


if __name__ == "__main__":
    unittest.main()
