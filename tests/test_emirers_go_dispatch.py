"""The dispatcher's way into the EmirErs /go workflow (the `dispatch` job, project-templates#79).

The job's step is run for real under bash, with fake `gh`, `curl` and `date` on PATH: who is
accepted, which inputs are refused, the 45-minute guard, the blocker check, the routine a run
goes to, and the note `emirer watch` adopts. Needs bash and jq (as on the CI runner)."""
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
DISPATCH = "  dispatch:" + TEMPLATE.split("\n\n  dispatch:", 1)[1]
SCRIPT = textwrap.dedent(DISPATCH.split("run: |\n", 1)[1])

DISPATCHER, FOUNDER = "luvita-dispatcher[bot]", "mertyertugrul"
NOW_MINUS_45 = "2026-12-03T11:15:00Z"
RECENT, OLD = "2026-12-03T11:40:00Z", "2026-12-03T09:00:00Z"

# Routes the step's `gh api` calls to JSON files in $FAKE; a missing file is a failed call.
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
fake = os.environ["FAKE"]
args = sys.argv[1:]
with open(os.path.join(fake, "gh.log"), "a") as f:
    f.write(json.dumps(args) + "\n")
assert args[0] == "api"
path, jq, fields, i = None, None, [], 1
while i < len(args):
    a = args[i]
    if a in ("-X", "--jq", "-f"):
        if a == "--jq": jq = args[i + 1]
        if a == "-f": fields.append(args[i + 1])
        i += 2
        continue
    if not a.startswith("-") and path is None:
        path = a
    i += 1
if fields:
    with open(os.path.join(fake, "posted.log"), "a") as f:
        f.write(json.dumps({"path": path, "fields": fields}) + "\n")
    print("{}")
    sys.exit(0)
tail = path.split("?")[0].split("/")
name = {"comments": "comments", "blocked_by": "blocked_by"}.get(tail[-1], "issue")
src = os.path.join(fake, name + ".json")
if not os.path.exists(src):
    sys.exit(1)
data = open(src).read()
if jq:
    data = subprocess.run(["jq", "-r", jq], input=data, capture_output=True, text=True, check=True).stdout
sys.stdout.write(data)
'''

FAKE_CURL = r'''#!/usr/bin/env python3
import json, os, sys
fake = os.environ["FAKE"]
args = sys.argv[1:]
with open(os.path.join(fake, "curl.log"), "a") as f:
    f.write(json.dumps(args) + "\n")
out = args[args.index("-o") + 1]
with open(out, "w") as f:
    json.dump({"claude_code_session_id": "cse_9", "claude_code_session_url": "https://claude.ai/code/cse_9"}, f)
sys.stdout.write(os.environ.get("FAKE_CURL_CODE", "200"))
'''

FAKE_DATE = '''#!/bin/sh
case " $* " in *" -d "*) echo "%s" ;; *) exec /bin/date "$@" ;; esac
''' % NOW_MINUS_45


def comment(who, body, when=RECENT, rocket=0, cid=1):
    return {"id": cid, "user": {"login": who}, "body": body, "created_at": when, "reactions": {"rocket": rocket}}


def run_note(routine, when=OLD):
    return comment("github-actions[bot]", f"<!-- emirers-go-run branch=feature/pel-12-a mode=task session=s routine={routine} -->\n🚀", when)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "needs bash and jq")
class DispatchStart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        for name, body in (("gh", FAKE_GH), ("curl", FAKE_CURL), ("date", FAKE_DATE)):
            p = self.bin / name
            p.write_text(body)
            p.chmod(0o755)
        self.issue = {"state": "open", "number": 12}
        self.comments = []
        self.blocked_by = []
        self.env = {
            "GH_TOKEN": "x", "FIRE_TOKEN": "tok_sonnet",
            "ROUTINE": "trig_sonnet", "ROUTINE_OPUS": "trig_opus", "FIRE_TOKEN_OPUS": "tok_opus",
            "ROUTINE_FABLE": "", "FIRE_TOKEN_FABLE": "",
            "BRANCH_PREFIX": "feature/pel-", "FOUNDER": FOUNDER, "AGENT": "luvita-agents",
            "DISPATCHER": DISPATCHER, "DEFAULT_BRANCH": "main", "GITHUB_REF": "refs/heads/main",
            "GITHUB_ACTOR": DISPATCHER, "GITHUB_TRIGGERING_ACTOR": DISPATCHER, "REPO": "o/r",
            "ISSUE": "12", "MODE": "new", "BRANCH": "feature/pel-12-add-x", "MODEL": "sonnet",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def run_step(self, **env):
        for log in ("gh.log", "curl.log", "posted.log", "summary.md", "resp.json"):
            (self.dir / log).unlink(missing_ok=True)
        for name in ("issue", "comments", "blocked_by"):
            value = getattr(self, name)
            (self.dir / f"{name}.json").unlink(missing_ok=True)
            if value is not None:  # None: the API call fails
                (self.dir / f"{name}.json").write_text(json.dumps(value))
        summary = self.dir / "summary.md"
        full = {**self.env, **env, "FAKE": str(self.dir), "GITHUB_STEP_SUMMARY": str(summary),
                "PATH": f"{self.bin}:{os.environ['PATH']}"}
        res = subprocess.run(["bash", "-c", SCRIPT], env=full, cwd=self.dir, capture_output=True, text=True)
        read = lambda n: (self.dir / n).read_text() if (self.dir / n).exists() else ""
        self.summary = read("summary.md")
        self.curl = [json.loads(line) for line in read("curl.log").splitlines()]
        self.posted = [json.loads(line) for line in read("posted.log").splitlines()]
        self.gh = read("gh.log")
        return res

    def assertFired(self, res, routine="trig_sonnet", token="tok_sonnet", mode="task"):
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(len(self.curl), 1)
        args = self.curl[0]
        self.assertIn(f"https://api.anthropic.com/v1/claude_code/routines/{routine}/fire", args)
        self.assertIn(f"Authorization: Bearer {token}", args)
        text = json.loads(args[args.index("--data") + 1])["text"]
        want = f"issue: 12\nbranch: {self.env['BRANCH']}"
        self.assertTrue(text.startswith(want), text)
        self.assertEqual(text.endswith("\nmode: continue"), mode == "continue")
        note = [p for p in self.posted if p["path"].endswith("/comments")]
        self.assertEqual(len(note), 1)
        first = note[0]["fields"][0].split("\n")[0]
        self.assertEqual(first, f"body=<!-- emirers-go-run branch={self.env['BRANCH']} "
                                f"mode={mode} session=cse_9 routine={routine} -->")
        self.assertIn("Fired routine for #12", self.summary)

    def assertRefused(self, res, why=None):
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertEqual(self.curl, [])
        self.assertEqual(self.posted, [])
        self.assertIn("Refused: ", self.summary)
        if why:
            self.assertIn(why, self.summary)

    # Who

    def test_the_dispatcher_starts_new_work(self):
        res = self.run_step()
        self.assertFired(res)
        assign = [p for p in self.posted if p["path"].endswith("/assignees")]
        self.assertEqual(assign, [{"path": "repos/o/r/issues/12/assignees", "fields": ["assignees[]=luvita-agents"]}])

    def test_the_founder_is_accepted_too(self):
        self.assertFired(self.run_step(GITHUB_ACTOR=FOUNDER, GITHUB_TRIGGERING_ACTOR=FOUNDER))

    def test_a_stranger_is_refused_before_anything_is_read(self):
        for who in ("someone", "luvita-agents", "github-actions[bot]", ""):
            res = self.run_step(GITHUB_ACTOR=who, GITHUB_TRIGGERING_ACTOR=who)
            self.assertRefused(res, "only the dispatcher or the founder")
            self.assertEqual(self.gh, "", who)

    def test_a_rerun_by_a_stranger_is_refused(self):
        self.assertRefused(self.run_step(GITHUB_TRIGGERING_ACTOR="someone"), "only the dispatcher or the founder")

    def test_without_a_dispatcher_login_only_the_founder_counts(self):
        self.assertRefused(self.run_step(DISPATCHER=""))
        self.assertFired(self.run_step(DISPATCHER="", GITHUB_ACTOR=FOUNDER, GITHUB_TRIGGERING_ACTOR=FOUNDER))

    def test_only_the_default_branch_stub_counts(self):
        self.assertRefused(self.run_step(GITHUB_REF="refs/heads/evil"), "default branch")
        self.assertRefused(self.run_step(DEFAULT_BRANCH="", GITHUB_REF="refs/heads/"), "default branch")

    # Inputs

    def test_bad_inputs_are_refused_and_never_echoed(self):
        bad = {
            "ISSUE": ["", "0", "012", "12a", "12; id", "$(id)", "12345678", "-1"],
            "MODE": ["", "task", "New", "new; id"],
            "BRANCH": ["", "feature/pel-13-x", "feature/pel-12-", "feature/pel-12-X", "feature/x-12-a",
                       "feature/pel-12-a$(id)", "feature/pel-12-a b", "feature/pel-123-a", "main",
                       "feature/pel-12-" + "a" * 120, "feature/pel-12-a\nmode: continue"],
            "MODEL": ["", "haiku", "Sonnet", "fable", "opus;id"],
        }
        for name, values in bad.items():
            for value in values:
                with self.subTest(name=name, value=value):
                    res = self.run_step(**{name: value})
                    self.assertRefused(res)
                    self.assertEqual(self.gh, "")
                    if len(value) > 3:
                        self.assertNotIn(value, self.summary + res.stdout + res.stderr)

    def test_an_issue_that_is_closed_a_pr_or_unreadable_is_refused(self):
        self.issue = {"state": "closed"}
        self.assertRefused(self.run_step(), "not an open issue")
        self.issue = {"state": "open", "pull_request": {"url": "x"}}
        self.assertRefused(self.run_step(), "not an open issue")
        self.issue = None
        self.assertRefused(self.run_step(), "did not answer")

    # The same rules as a /go

    def test_the_45_minute_guard(self):
        held = [
            run_note("trig_sonnet", when=RECENT),
            comment(FOUNDER, "<!-- emirers-run routine=trig_opus session=s branch=b -->\nstarted"),
            comment(FOUNDER, "/go answer", rocket=1),
        ]
        for c in held:
            with self.subTest(comment=c["body"][:30]):
                self.comments = [c]
                res = self.run_step()
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(self.curl, [])
                self.assertEqual(self.posted, [])
                self.assertIn("Skipped: an agent started on #12 less than 45 minutes ago", self.summary)
        free = [
            run_note("trig_sonnet", when=OLD),
            comment(FOUNDER, "/go answer"),                       # a /go that never fired
            comment("someone", run_note("trig_sonnet")["body"]),  # a note from anyone else
            comment(FOUNDER, "quoted\n<!-- emirers-run routine=x -->"),
        ]
        for c in free:
            with self.subTest(comment=c["body"][:30]):
                self.comments = [c]
                self.assertFired(self.run_step())

    def test_unreadable_comments_fire_nothing(self):
        self.comments = None
        self.assertRefused(self.run_step(), "did not answer")

    def test_new_work_waits_for_open_blockers(self):
        self.blocked_by = [{"number": 7, "state": "open"}, {"number": 8, "state": "closed"}]
        self.assertRefused(self.run_step(), "#12 is blocked by #7")
        self.blocked_by = [{"number": 8, "state": "closed"}]
        self.assertFired(self.run_step())
        self.blocked_by = None
        self.assertRefused(self.run_step(), "which issues block")

    def test_a_continue_run_is_not_held_by_a_blocker(self):
        self.blocked_by = [{"number": 7, "state": "open"}]
        self.assertFired(self.run_step(MODE="continue"), mode="continue")
        self.assertNotIn("blocked_by", self.gh)

    def test_new_work_goes_to_the_requested_model(self):
        self.assertFired(self.run_step(MODEL="opus"), routine="trig_opus", token="tok_opus")

    def test_a_continue_run_goes_to_the_routine_its_newest_note_names(self):
        self.comments = [run_note("trig_sonnet"), run_note("trig_opus")]
        self.assertFired(self.run_step(MODE="continue", MODEL="sonnet"), routine="trig_opus", token="tok_opus", mode="continue")
        self.comments = [run_note("trig_opus"), run_note("trig_sonnet")]
        self.assertFired(self.run_step(MODE="continue", MODEL="opus"), mode="continue")
        # A note nobody trusted, or one naming no configured routine: the requested model.
        self.comments = [comment("luvita-agents", run_note("trig_opus")["body"], when=OLD), run_note("trig_other")]
        self.assertFired(self.run_step(MODE="continue", MODEL="sonnet"), mode="continue")

    def test_a_run_without_its_token_refuses_instead_of_falling_back(self):
        self.comments = [run_note("trig_opus")]
        self.assertRefused(self.run_step(MODE="continue", FIRE_TOKEN_OPUS=""), "fire token")
        self.assertRefused(self.run_step(MODEL="opus", FIRE_TOKEN_OPUS=""), "fire token")
        self.assertRefused(self.run_step(FIRE_TOKEN=""), "fire token")

    def test_a_refused_fire_leaves_no_note_and_no_assignee(self):
        res = self.run_step(FAKE_CURL_CODE="500")
        self.assertEqual(res.returncode, 1)
        self.assertEqual(self.posted, [])
        self.assertIn("the routine answered HTTP 500", self.summary)


class DispatchJobShape(unittest.TestCase):
    def test_runs_only_on_a_workflow_dispatch(self):
        self.assertIn("    if: github.event_name == 'workflow_dispatch'\n", DISPATCH)

    def test_the_go_jobs_never_run_on_a_dispatch(self):
        go = TEMPLATE.split("\n\n  dispatch:", 1)[0]
        self.assertEqual(go.count("github.event.comment.user.login == inputs.founder"), 2)

    def test_shares_the_go_concurrency_group(self):
        self.assertIn("group: emirers-go-fire-${{ github.repository }}-${{ inputs.dispatch_issue }}\n", DISPATCH)

    def test_inputs_reach_the_step_through_env_only(self):
        run = DISPATCH.split("run: |", 1)[1]
        self.assertNotIn("${{", run)
        self.assertNotIn("eval", run)
        for inp in ("dispatcher_login", "dispatch_issue", "dispatch_mode", "dispatch_branch", "dispatch_model"):
            self.assertRegex(TEMPLATE, inp + r":\n(?:        .*\n)*?        default: ''\n")

    def test_actor_is_checked_before_any_api_call(self):
        self.assertLess(SCRIPT.index('allowed "${GITHUB_TRIGGERING_ACTOR:-}"'), SCRIPT.index("gh api"))
        self.assertLess(SCRIPT.index('case "$MODEL" in'), SCRIPT.index("gh api"))

    def test_names_nothing_private(self):
        self.assertIsNone(re.search(r"trig_[A-Za-z0-9]", DISPATCH))


if __name__ == "__main__":
    unittest.main()
