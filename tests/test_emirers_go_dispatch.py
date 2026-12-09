"""The dispatcher's start through the shared /go workflow (project-templates#79): the `dispatch` job's
step is run for real, with stand-ins for `gh`, `curl` and `date`, so who is accepted, what is refused
and what is fired are checked by behaviour, not only by reading the text. Standard library + jq."""
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
TEMPLATE = (ROOT / ".github" / "workflows" / "emirers-go.yml").read_text(encoding="utf-8")
DISPATCH = "  dispatch:\n" + TEMPLATE.split("\n  dispatch:\n", 1)[1]
SCRIPT = textwrap.dedent(DISPATCH.split("run: |\n", 1)[1])

# What `emirer watch` adopts a run by (emirers scripts/followup.py GO_RUN_RE).
GO_RUN_RE = re.compile(r"<!-- emirers-go-run branch=([a-z0-9][a-z0-9._/-]*) mode=(task|continue) "
                       r"session=([A-Za-z0-9_-]+)(?: routine=(trig_[A-Za-z0-9]+))?(?: request=([A-Za-z0-9_-]+))? -->")
NOW, SINCE = "2026-12-03T12:00:00Z", "2026-12-03T11:15:00Z"
RECENT, OLD = "2026-12-03T11:50:00Z", "2026-12-03T10:00:00Z"
BOT, FOUNDER, APP = "github-actions[bot]", "mertyertugrul", "dispatcher-app[bot]"

# Each stand-in logs one JSON line per call: ["GET", path] / ["POST", path, fields] / ["FIRE", url, auth, data].
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
path = next(a for a in args if a.startswith("repos/"))
log = open(os.environ["FAKE_LOG"], "a")
if "-f" in args:
    log.write(json.dumps(["POST", path, [args[i + 1] for i, a in enumerate(args) if a == "-f"]]) + "\n")
    print("{}"); sys.exit(0)
log.write(json.dumps(["GET", path]) + "\n")
if os.environ.get("FAKE_FAIL") and os.environ["FAKE_FAIL"] in path:
    sys.exit(1)
if path.endswith("/dependencies/blocked_by"):
    print(os.environ.get("FAKE_BLOCKERS", "[]"))
elif "/comments" in path:
    print(os.environ.get("FAKE_COMMENTS", "[]"))
else:
    print(os.environ.get("FAKE_ISSUE", '{"state": "open"}'))
'''

FAKE_CURL = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
out = args[args.index("-o") + 1]
url = next(a for a in args if a.startswith("https://"))
auth = next(args[i + 1] for i, a in enumerate(args) if a == "-H" and args[i + 1].startswith("Authorization:"))
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(["FIRE", url, auth, args[args.index("--data") + 1]]) + "\n")
open(out, "w").write('{"claude_code_session_id": "cse_9", "claude_code_session_url": "https://claude.ai/code/cse_9"}')
print(os.environ.get("FAKE_HTTP", "200"), end="")
'''

FAKE_DATE = f'#!/bin/sh\necho {SINCE}\n'   # what `date -d "45 minutes ago"` gives at NOW


def comment(who, body, at=RECENT, cid=1):
    return {"id": cid, "user": {"login": who}, "body": body, "created_at": at}


def go_marker(routine, branch="feature/pel-7-a", mode="task"):
    return f"<!-- emirers-go-run branch={branch} mode={mode} session=cse_1 routine={routine} -->\n🚀 started"


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "needs jq and bash")
class DispatcherStart(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        bin_ = self.dir / "bin"
        bin_.mkdir()
        for name, body in (("gh", FAKE_GH), ("curl", FAKE_CURL), ("date", FAKE_DATE)):
            (bin_ / name).write_text(body)
            (bin_ / name).chmod(0o755)
        (self.dir / "step.sh").write_text(SCRIPT)
        self.env = {
            "PATH": f"{bin_}:{os.environ['PATH']}", "FAKE_LOG": str(self.dir / "log"),
            "GITHUB_STEP_SUMMARY": str(self.dir / "summary"), "GH_TOKEN": "gh_tok",
            "FIRE_TOKEN": "tok_sonnet", "ROUTINE": "trig_sonnet",
            "ROUTINE_OPUS": "trig_opus", "FIRE_TOKEN_OPUS": "tok_opus",
            "ROUTINE_FABLE": "", "FIRE_TOKEN_FABLE": "",
            "BRANCH_PREFIX": "feature/pel-", "FOUNDER": FOUNDER, "AGENT": "luvita-agents",
            "DISPATCHER": APP, "ACTOR": APP, "TRIGGERING": APP, "REPO": "o/r",
            "IN_ISSUE": "7", "IN_MODE": "new", "IN_BRANCH": "feature/pel-7-fix-it", "IN_MODEL": "sonnet",
            "IN_REQUEST": "", "IN_FOCUS": "",
        }

    def tearDown(self):
        shutil.rmtree(self.dir)

    def run_step(self, **over):
        env = dict(self.env, **{k: (json.dumps(v) if not isinstance(v, str) else v) for k, v in over.items()})
        proc = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", str(self.dir / "step.sh")],
                              cwd=self.dir, env=env, capture_output=True, text=True, timeout=30)
        log = [json.loads(ln) for ln in (self.dir / "log").read_text().splitlines()] if (self.dir / "log").exists() else []
        summary = (self.dir / "summary").read_text() if (self.dir / "summary").exists() else ""
        return proc, log, summary

    def fires(self, log):
        return [entry[1:] for entry in log if entry[0] == "FIRE"]

    def posts(self, log):
        return [entry[1:] for entry in log if entry[0] == "POST"]

    def assert_refused(self, proc, log, summary, gh_calls=False):
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("Refused:", summary)
        self.assertEqual(self.fires(log), [])
        self.assertEqual(self.posts(log), [])
        if not gh_calls:
            self.assertEqual(log, [], "nothing is read before the start is accepted")

    # --- who -------------------------------------------------------------------------------------

    def test_dispatcher_start_is_accepted_and_leaves_the_marker_watch_adopts(self):
        proc, log, summary = self.run_step()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        [(url, auth, data)] = self.fires(log)
        self.assertEqual(url, "https://api.anthropic.com/v1/claude_code/routines/trig_sonnet/fire")
        self.assertEqual(auth, "Authorization: Bearer tok_sonnet")
        self.assertEqual(json.loads(data), {"text": "issue: 7\nbranch: feature/pel-7-fix-it"})
        assign, note = self.posts(log)
        self.assertEqual(assign, ["repos/o/r/issues/7/assignees", ["assignees[]=luvita-agents"]])
        self.assertEqual(note[0], "repos/o/r/issues/7/comments")
        first = note[1][0].removeprefix("body=").split("\n")[0]
        m = GO_RUN_RE.fullmatch(first)
        self.assertIsNotNone(m, first)
        self.assertEqual(m.groups(), ("feature/pel-7-fix-it", "task", "cse_9", "trig_sonnet", None))
        self.assertIn("Fired routine for #7 (task)", summary)
        # Assigned only after the routine accepted.
        kinds = [(e[0], e[1]) for e in log]
        self.assertLess(kinds.index(("FIRE", url)), kinds.index(("POST", "repos/o/r/issues/7/assignees")))

    def test_the_founder_is_accepted(self):
        proc, log, _ = self.run_step(ACTOR=FOUNDER, TRIGGERING=FOUNDER)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.fires(log)), 1)

    def test_a_stranger_is_refused_before_anything_is_read(self):
        for actor, trig in (("someone", "someone"), ("luvita-agents", "luvita-agents"), (BOT, BOT),
                            (APP, "someone"), ("someone", APP), ("", "")):
            proc, log, summary = self.run_step(ACTOR=actor, TRIGGERING=trig)
            self.assert_refused(proc, log, summary)
            self.assertIn("only the dispatcher or the founder", summary)
            (self.dir / "summary").unlink()

    def test_no_dispatcher_configured_means_the_founder_only(self):
        proc, log, summary = self.run_step(DISPATCHER="")
        self.assert_refused(proc, log, summary)
        proc, log, _ = self.run_step(DISPATCHER="", ACTOR=FOUNDER, TRIGGERING=FOUNDER)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    # --- what ------------------------------------------------------------------------------------

    def test_bad_inputs_are_refused_before_anything_is_read(self):
        bad = [
            {"IN_ISSUE": ""}, {"IN_ISSUE": "07"}, {"IN_ISSUE": "7 "}, {"IN_ISSUE": "7;id"}, {"IN_ISSUE": "$(id)"},
            {"IN_ISSUE": "12345678"}, {"IN_ISSUE": "7\n8"},
            {"IN_MODE": ""}, {"IN_MODE": "task"}, {"IN_MODE": "New"}, {"IN_MODE": "new\n"},
            {"IN_BRANCH": ""}, {"IN_BRANCH": "feature/pel-7-"}, {"IN_BRANCH": "feature/pel-8-x"},
            {"IN_BRANCH": "feature/pel-77-x"}, {"IN_BRANCH": "main"}, {"IN_BRANCH": "feature/pel-7-$(id)"},
            {"IN_BRANCH": "feature/pel-7-a b"}, {"IN_BRANCH": "feature/pel-7-A"}, {"IN_BRANCH": "feature/pel-7-a/../b"},
            {"IN_BRANCH": "feature/pel-7-a\nx"}, {"IN_BRANCH": "feature/pel-7-" + "a" * 120},
            {"IN_MODEL": ""}, {"IN_MODEL": "haiku"}, {"IN_MODEL": "Sonnet"}, {"IN_MODEL": "fable"},
            {"BRANCH_PREFIX": "feature/pel-*"},
        ]
        for over in bad:
            with self.subTest(**over):
                proc, log, summary = self.run_step(**over)
                self.assert_refused(proc, log, summary)
                for value in over.values():
                    if value and value != "fable":   # a known model this repo lacks is named
                        self.assertNotIn(value, summary, "a refusal names the field, not the value")
                (self.dir / "summary").unlink()

    def test_only_an_open_issue(self):
        for issue, why in (({"state": "closed"}, "closed"), ({"state": "open", "pull_request": {}}, "a PR")):
            proc, log, summary = self.run_step(FAKE_ISSUE=issue)
            self.assert_refused(proc, log, summary, gh_calls=True)
            self.assertIn(why, summary)
            (self.dir / "summary").unlink()

    def test_unreadable_github_fires_nothing(self):
        for part in ("issues/7", "/comments", "/blocked_by"):
            fail = "repos/o/r/issues/7" if part == "issues/7" else part
            proc, log, summary = self.run_step(FAKE_FAIL=fail)
            self.assert_refused(proc, log, summary, gh_calls=True)
            (self.dir / "summary").unlink()

    # --- the /go rules ---------------------------------------------------------------------------

    def test_the_45_minute_gap(self):
        held = [comment(BOT, go_marker("trig_sonnet")), comment(FOUNDER, "<!-- emirers-run routine=trig_opus session=c branch=b -->\nx")]
        for c in held:
            proc, log, summary = self.run_step(FAKE_COMMENTS=[c])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(self.fires(log), [])
            self.assertIn("less than 45 minutes ago", summary)
            (self.dir / "summary").unlink(); (self.dir / "log").unlink()
        # An older marker, or a recent one written by anyone else, holds nothing back.
        for c in (comment(BOT, go_marker("trig_sonnet"), at=OLD), comment("someone", go_marker("trig_sonnet")),
                  comment(BOT, "quoted\n" + go_marker("trig_sonnet"))):
            proc, log, _ = self.run_step(FAKE_COMMENTS=[c])
            self.assertEqual(len(self.fires(log)), 1, c)
            (self.dir / "log").unlink()

    def test_an_open_blocker_holds_back_new_work_only(self):
        blockers = [{"number": 3, "state": "open"}, {"number": 4, "state": "closed"}]
        proc, log, summary = self.run_step(FAKE_BLOCKERS=blockers)
        self.assert_refused(proc, log, summary, gh_calls=True)
        self.assertIn("blocked by #3", summary)
        self.assertNotIn("#4", summary)
        (self.dir / "log").unlink()
        proc, log, _ = self.run_step(FAKE_BLOCKERS=blockers, IN_MODE="continue")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn(["GET", "repos/o/r/issues/7/dependencies/blocked_by"], log)
        [(_, _, data)] = self.fires(log)
        self.assertEqual(json.loads(data)["text"], "issue: 7\nbranch: feature/pel-7-fix-it\nmode: continue")

    def test_new_work_uses_the_model_asked_for(self):
        proc, log, _ = self.run_step(IN_MODEL="opus")
        [(url, auth, _)] = self.fires(log)
        self.assertTrue(url.endswith("/trig_opus/fire"))
        self.assertEqual(auth, "Authorization: Bearer tok_opus")

    def test_a_continue_run_goes_to_its_newest_markers_routine(self):
        cases = [
            ([comment(BOT, go_marker("trig_opus"), at=OLD)], "sonnet", "trig_opus"),
            ([comment(BOT, go_marker("trig_opus"), at=OLD, cid=1), comment(BOT, go_marker("trig_sonnet"), at=OLD, cid=2)], "opus", "trig_sonnet"),
            ([comment(BOT, go_marker("trig_unknown"), at=OLD)], "opus", "trig_sonnet"),
            ([comment("someone", go_marker("trig_opus"), at=OLD)], "sonnet", "trig_sonnet"),
            ([], "opus", "trig_opus"),
        ]
        for comments, model, want in cases:
            proc, log, _ = self.run_step(FAKE_COMMENTS=comments, IN_MODE="continue", IN_MODEL=model)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            [(url, _, _)] = self.fires(log)
            self.assertTrue(url.endswith(f"/{want}/fire"), (comments, model, url))
            (self.dir / "log").unlink()

    def test_a_missing_token_refuses_instead_of_falling_back(self):
        proc, log, summary = self.run_step(FIRE_TOKEN_OPUS="", IN_MODEL="opus")
        self.assert_refused(proc, log, summary, gh_calls=True)
        self.assertIn("EMIRERS_FIRE_TOKEN_OPUS", summary)
        (self.dir / "summary").unlink(); (self.dir / "log").unlink()
        proc, log, summary = self.run_step(FIRE_TOKEN_OPUS="", IN_MODE="continue",
                                           FAKE_COMMENTS=[comment(BOT, go_marker("trig_opus"), at=OLD)])
        self.assert_refused(proc, log, summary, gh_calls=True)
        (self.dir / "summary").unlink(); (self.dir / "log").unlink()
        proc, log, summary = self.run_step(FIRE_TOKEN="")
        self.assert_refused(proc, log, summary, gh_calls=True)

    def test_a_refused_fire_leaves_no_marker_and_no_assignee(self):
        proc, log, summary = self.run_step(FAKE_HTTP="500")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(len(self.fires(log)), 1)
        self.assertEqual(self.posts(log), [])
        self.assertIn("HTTP 500", summary)

    # --- the dispatcher's request id and focus (emirers EM-266) ------------------------------------

    def marker_of(self, log):
        note = self.posts(log)[-1]
        return GO_RUN_RE.fullmatch(note[1][0].removeprefix("body=").split("\n")[0])

    def test_the_request_id_comes_back_in_the_marker(self):
        proc, log, _ = self.run_step(IN_REQUEST="r-20261209T2200-abc_1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        m = self.marker_of(log)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(5), "r-20261209T2200-abc_1")

    def test_no_request_id_writes_none(self):
        proc, log, _ = self.run_step(IN_REQUEST="")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIsNone(self.marker_of(log).group(5))

    def test_a_bad_request_id_is_refused_before_anything_is_read(self):
        for bad in ("a b", "x;id", "$(id)", "a\nb", "a" * 101, "r=1", "a-->"):
            with self.subTest(bad=bad):
                proc, log, summary = self.run_step(IN_REQUEST=bad)
                self.assert_refused(proc, log, summary)
                self.assertIn("dispatch_request", summary)
                (self.dir / "summary").unlink()

    def test_focus_reaches_a_continue_run(self):
        proc, log, _ = self.run_step(IN_MODE="continue", IN_FOCUS="threads-and-conflicts")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        [(_, _, data)] = self.fires(log)
        self.assertEqual(json.loads(data)["text"],
                         "issue: 7\nbranch: feature/pel-7-fix-it\nmode: continue\nfocus: threads-and-conflicts")

    def test_focus_is_refused_on_new_work_or_when_malformed(self):
        for over in ({"IN_FOCUS": "threads"}, {"IN_MODE": "continue", "IN_FOCUS": "Threads"},
                     {"IN_MODE": "continue", "IN_FOCUS": "a b"}, {"IN_MODE": "continue", "IN_FOCUS": "x\nmode: task"}):
            with self.subTest(**over):
                proc, log, summary = self.run_step(**over)
                self.assert_refused(proc, log, summary)
                self.assertIn("dispatch_focus", summary)
                (self.dir / "summary").unlink()


class DispatchJobText(unittest.TestCase):
    def test_runs_only_for_workflow_dispatch_and_never_for_a_comment(self):
        self.assertIn("    if: github.event_name == 'workflow_dispatch'\n", DISPATCH)
        self.assertNotIn("workflow_dispatch", TEMPLATE.split("\n  dispatch:\n", 1)[0].split("\njobs:\n", 1)[1])

    def test_inputs_reach_the_step_through_env_only(self):
        self.assertNotIn("${{", SCRIPT)
        for name in ("dispatch_issue", "dispatch_mode", "dispatch_branch", "dispatch_model", "dispatch_request",
                     "dispatch_focus", "dispatcher_login"):
            self.assertRegex(TEMPLATE, rf"\n      {name}:\n(?:        .*\n)*?        default: ''\n")
        self.assertNotIn("eval", SCRIPT)

    def test_shares_the_go_jobs_group_for_the_same_issue(self):
        self.assertIn("      group: emirers-go-fire-${{ github.repository }}-${{ inputs.dispatch_issue }}\n", DISPATCH)
        self.assertIn("      group: emirers-go-fire-${{ github.repository }}-${{ github.event.issue.number }}\n", TEMPLATE)

    def test_both_actors_are_checked(self):
        self.assertIn("ACTOR: ${{ github.actor }}", DISPATCH)
        self.assertIn("TRIGGERING: ${{ github.triggering_actor }}", DISPATCH)
        self.assertIn('if ! ok_who "$ACTOR" || ! ok_who "$TRIGGERING"; then', SCRIPT)


if __name__ == "__main__":
    unittest.main()
