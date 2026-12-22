"""The EmirErs /go reusable workflow (.github/workflows/emirers-go.yml): the rules its callers
rely on. Standard library only; the step body is read as text, so a refactor that drops one of
these guarantees fails here before any consumer picks it up."""
import datetime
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
# The /go jobs (fire, explain) and the dispatcher's job (project-templates#79) are read apart, so each
# job's guarantees are checked on that job alone.
GO, DISPATCH = TEMPLATE.split("\n  dispatch:\n", 1)
DISPATCH = "  dispatch:\n" + DISPATCH
FIRE = GO.split("  explain:", 1)[0]
EXPLAIN = "  explain:" + GO.split("  explain:", 1)[1]
RUNS = [part.split("\n\n  explain:")[0] for part in GO.split("run: |")[1:]]


def condition(job):
    return re.search(r"if: >-\n((?:\s{6}.*\n)+)", job).group(1)


class ReusableWorkflow(unittest.TestCase):
    def test_is_a_reusable_workflow_with_the_stub_contract(self):
        self.assertIn("on:\n  workflow_call:\n", TEMPLATE)
        for inp in ("routine_id:", "routine_opus_id:", "routine_fable_id:", "branch_prefix:", "founder:", "agent:"):
            self.assertIn(inp, TEMPLATE)
        self.assertIn("secrets:\n      fire_token:", TEMPLATE)
        self.assertIn("      fire_token_opus:\n        description:", TEMPLATE)
        self.assertIn("      fire_token_fable:\n        description:", TEMPLATE)
        for ref in ("${{ inputs.routine_id }}", "${{ inputs.branch_prefix }}", "${{ secrets.fire_token }}"):
            self.assertIn(ref, FIRE)

    def test_fire_runs_for_the_founders_go_on_any_open_issue(self):
        cond = condition(FIRE)
        for part in ("github.event.comment.user.login == inputs.founder", "!github.event.issue.pull_request",
                     "github.event.issue.state == 'open'", "startsWith(github.event.comment.body, '/go')"):
            self.assertIn(part, cond)
        self.assertNotIn("labels", cond)
        self.assertNotIn("assignees", cond)

    def test_a_go_where_it_cannot_act_is_explained(self):
        cond = condition(EXPLAIN)
        self.assertIn("github.event.comment.user.login == inputs.founder", cond)
        self.assertIn("(github.event.issue.pull_request || github.event.issue.state != 'open')", cond)
        self.assertIn("content=confused", EXPLAIN)

    def test_mode_choice(self):
        """An open PR from any agent branch wins; a waiting agent continues on its newest live branch
        (no merged or closed PR); otherwise new work on a fresh branch."""
        self.assertIn('case " $LABELS " in *" needs-decision "*|*" stuck "*) waiting=1 ;; esac', FIRE)
        self.assertIn('fresh="${BRANCH_PREFIX}${ISSUE}-go-$(date -u +%m%d%H%M)"', FIRE)
        self.assertIn("select(.head.ref | test($re))", FIRE)
        self.assertIn("state=closed&per_page=1", FIRE)
        order = [FIRE.index(x) for x in ('if [ -n "$open_branch" ]; then', 'elif [ -n "$waiting" ]; then',
                                         '            mode="task"')]
        self.assertEqual(order, sorted(order))
        self.assertIn('mode="continue"; branch=$open_branch; what="continuing on PR #$open_pr"', FIRE)
        self.assertIn('mode="continue"; branch=${live:-$fresh}', FIRE)
        self.assertIn('mode="task"; branch=$fresh', FIRE)
        self.assertIn("printf 'issue: %s\\nbranch: %s\\nmode: continue' \"$ISSUE\" \"$branch\"", FIRE)
        self.assertIn("printf 'issue: %s\\nbranch: %s' \"$ISSUE\" \"$branch\"", FIRE)

    def test_fresh_branch_passes_the_routine_branch_check(self):
        """The routine's TASK step 1 regex (emirers routines/dispatch-prompt.md) must accept a fresh branch."""
        check = r"^[a-z0-9][a-z0-9._-]*/([a-z0-9]+-)?123-[a-z0-9-]+$"
        for prefix in ("feature/pel-", "mertyertugrul/mer-", "feature/"):
            self.assertIsNotNone(re.match(check, f"{prefix}123-go-10101040"), prefix)

    def test_blockers_gate_only_new_work_and_fail_closed(self):
        gate = FIRE.index('if [ "$mode" = "task" ]; then')
        self.assertLess(FIRE.index('mode="task"; branch=$fresh'), gate)
        self.assertGreater(FIRE.index("dependencies/blocked_by"), gate)
        self.assertIn('if ! blockers=$(gh api "repos/$REPO/issues/$ISSUE/dependencies/blocked_by"', FIRE)
        self.assertNotIn('2>/dev/null || echo ""', FIRE)

    def test_assignment_only_after_an_accepted_fire(self):
        """A failed fire must never leave an agent-owned issue with nothing behind it."""
        self.assertGreater(FIRE.index('-f "assignees[]=$AGENT"'), FIRE.index("react rocket"))
        self.assertIn('-f "assignees[]=$AGENT" >/dev/null 2>&1 || true', FIRE)

    def test_nothing_after_a_fire_can_fail_the_step(self):
        """Once the routine accepted the fire, 🚀 comes first and the trap is off: a parse error must not
        drop the 🚀 (the dedupe key) or the marker (what watch adopts)."""
        after = FIRE.split('case "$code" in', 1)[1]
        self.assertLess(after.index("trap - ERR"), after.index("react rocket"))
        self.assertLess(after.index("react rocket"), after.index("session=$(jq"))

    def test_marker_shape_watch_adopts(self):
        line = re.search(r"say \"(<!-- emirers-go-run [^\"]*-->)", FIRE).group(1)
        self.assertEqual(line, "<!-- emirers-go-run branch=$branch mode=$mode session=$session routine=$fire_routine -->")

    def test_comment_text_never_reaches_a_command(self):
        """Untrusted text goes through env only; `${{ … }}` inside `run:` would be script injection."""
        self.assertEqual(len(RUNS), 2)
        for run in RUNS:
            self.assertNotIn("${{", run)
            self.assertNotIn("$BODY", run.split("first=", 1)[1].split("\n", 1)[1])
        self.assertEqual(TEMPLATE.count("BODY: ${{ github.event.comment.body }}"), 2)

    def test_only_a_go_that_fired_holds_the_next_one_back(self):
        """A /go that failed (😕) or was skipped (👀) never blocks a retry: only 🚀 ones, older ones,
        first line only."""
        self.assertIn("select((.reactions.rocket // 0) > 0)", RUNS[0])
        self.assertIn(".id < $me", RUNS[0])
        self.assertIn('split("\\n")[0]', RUNS[0])
        self.assertIn("react rocket", RUNS[0])

    def test_branch_key_starts_with_a_letter(self):
        """Issue 3 must not match another issue's `x/12-3-foo`."""
        m = re.search(r're="(.*)"', TEMPLATE).group(1).replace("${ISSUE}", "3")
        self.assertIsNone(re.match(m, "feature/12-3-foo"))
        for ok in ("feature/pel-3-x", "feature/3-x", "mertyertugrul/mer-3-a-b"):
            self.assertIsNotNone(re.match(m, ok), ok)
        self.assertIsNone(re.match(m, "feature/pel-33-x"))

    def test_failures_still_react_and_never_die_on_sigpipe(self):
        self.assertIn("set -Eeuo pipefail", RUNS[0])
        self.assertIn("trap 'react confused' ERR", RUNS[0])
        for run in RUNS:
            self.assertNotIn("head -n", run)

    def test_fire_serializes_per_issue_under_its_own_group(self):
        """Not the stub's group name: a called job in its caller's group would wait for the caller forever."""
        self.assertIn("    concurrency:\n      group: emirers-go-fire-${{ github.repository }}-${{ github.event.issue.number }}\n"
                      "      cancel-in-progress: false\n", FIRE)

    def test_least_privilege(self):
        self.assertIn("permissions:\n  contents: read\n  issues: write\n  pull-requests: read\n", TEMPLATE)
        self.assertEqual(GO.count("secrets."), 3)
        self.assertEqual(DISPATCH.count("secrets."), 3)


JQ = re.search(r"jq -rs --arg founder \"\$FOUNDER\" '(\[add // \[\] \| \.\[\]\n.*?last // \"\")'", FIRE, re.S).group(1)
OPUS, FABLE, SONNET = "trig_opus", "trig_fable", "trig_sonnet"
BOT, FOUNDER = "github-actions[bot]", "mertyertugrul"


def marked(*comments):
    """What the workflow's marker filter returns for (author, body) comments, oldest first."""
    data = json.dumps([{"user": {"login": who}, "body": body} for who, body in comments])
    out = subprocess.run(["jq", "-rs", "--arg", "founder", FOUNDER, JQ], input=data, capture_output=True,
                         text=True, check=True)
    return out.stdout.strip()


def marker(routine=None):
    """The /go workflow's own marker (github-actions[bot])."""
    extra = f" routine={routine}" if routine else ""
    return f"<!-- emirers-go-run branch=feature/x/1-a mode=continue session=s_1{extra} -->\n🚀 `/go` started an agent"


def dispatched(routine):
    """emirer dispatch's marker (the founder's login; emirers#237)."""
    return f"<!-- emirers-run routine={routine} session=cse_1 branch=feature/x-1-a -->\nEmirErs started an agent"


# Stand-ins for the held-back test: `gh` answers any read with FAKE_COMMENTS and logs every write,
# `curl` (the fire) only leaves a trace.
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if "-f" in args:
    path = next(a for a in args if a.startswith("repos/"))
    with open(os.environ["FAKE_LOG"], "a") as log:
        log.write(json.dumps([path, args[args.index("-f") + 1]]) + "\n")
else:
    print(os.environ["FAKE_COMMENTS"])
'''
FAKE_CURL = '#!/bin/sh\necho \'["FIRED", ""]\' >> "$FAKE_LOG"\nprintf 500\n'


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "needs jq and bash")
class HeldBack(unittest.TestCase):
    """A /go inside the 45-minute gap starts nothing and says so on the issue (emirers#315). The step is
    run for real, with stand-ins for `gh` and `curl`."""

    def run_step(self, comments):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            for name, body in (("gh", FAKE_GH), ("curl", FAKE_CURL)):
                (tmp / name).write_text(body)
                (tmp / name).chmod(0o755)
            env = {"PATH": f"{tmp}:{os.environ['PATH']}", "FAKE_LOG": str(tmp / "log"),
                   "FAKE_COMMENTS": json.dumps(comments), "FIRE_TOKEN": "tok", "ROUTINE": "trig_sonnet",
                   "ROUTINE_OPUS": "", "ROUTINE_FABLE": "", "BRANCH_PREFIX": "feature/x-", "FOUNDER": FOUNDER,
                   "AGENT": "luvita-agents", "REPO": "o/r", "ISSUE": "7", "COMMENT_ID": "99",
                   "BODY": "/go again", "LABELS": "", "ASSIGNEES": ""}
            proc = subprocess.run(["bash", "-c", textwrap.dedent(RUNS[0])], cwd=tmp, env=env,
                                  capture_output=True, text=True, timeout=30)
            log = (tmp / "log").read_text().splitlines() if (tmp / "log").exists() else []
        return proc, [json.loads(line) for line in log]

    def test_it_names_the_newest_go_that_fired_and_when_to_send_it_again(self):
        now = datetime.datetime.now(datetime.timezone.utc)

        def go(cid, minutes, rockets):
            at = now - datetime.timedelta(minutes=minutes)
            return {"id": cid, "user": {"login": FOUNDER}, "body": "/go", "created_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "html_url": f"https://github.com/o/r/issues/7#issuecomment-{cid}", "reactions": {"rocket": rockets}}

        proc, log = self.run_step([go(1, 40, 1), go(2, 20, 1), go(3, 5, 0)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual([path for path, _ in log],
                         ["repos/o/r/issues/comments/99/reactions", "repos/o/r/issues/7/comments"])
        self.assertEqual(log[0][1], "content=eyes")
        said = log[1][1]
        self.assertIn("did not start an agent, and it is not queued", said)
        self.assertIn("(https://github.com/o/r/issues/7#issuecomment-2)", said)
        self.assertIn((now + datetime.timedelta(minutes=26)).strftime("after %H:%M UTC"), said)
        self.assertFalse(said.startswith("body=/go"), "the answer must never read as a /go")


GATE = 'if [ "$mode" = "continue" ] && [ -n "$ROUTINE_OPUS$ROUTINE_FABLE" ]; then'


class StartedRoutine(unittest.TestCase):
    """A continue run goes back to the routine the run started on (Opus or Fable); everything else stays on Sonnet."""

    def test_only_for_a_continue_run_with_an_opus_or_fable_routine_configured(self):
        self.assertIn(GATE, FIRE)
        self.assertIn("fire_routine=$ROUTINE; fire_token=$FIRE_TOKEN\n", FIRE)
        self.assertIn('if [ -n "$ROUTINE_OPUS" ] && [ "$marked" = "$ROUTINE_OPUS" ]; then', FIRE)
        self.assertIn('elif [ -n "$ROUTINE_FABLE" ] && [ "$marked" = "$ROUTINE_FABLE" ]; then', FIRE)
        self.assertIn("model=Opus; want_token=$FIRE_TOKEN_OPUS; secret=EMIRERS_FIRE_TOKEN_OPUS", FIRE)
        self.assertIn("model=Fable; want_token=$FIRE_TOKEN_FABLE; secret=EMIRERS_FIRE_TOKEN_FABLE", FIRE)
        self.assertIn("fire_routine=$marked; fire_token=$want_token", FIRE)
        # Chosen before the fire, after the mode (and the task-only blocker gate) is known.
        self.assertGreater(FIRE.index(GATE), FIRE.index('mode="task"; branch=$fresh'))
        self.assertLess(FIRE.index(GATE), FIRE.index('case "$code" in'))
        self.assertIn("routines/$fire_routine/fire", FIRE)
        self.assertIn("Bearer $fire_token", FIRE)
        self.assertNotIn("routines/$ROUTINE/fire", FIRE)
        self.assertNotIn("Bearer $FIRE_TOKEN\"", FIRE)

    def test_an_empty_marker_never_matches_an_unconfigured_routine(self):
        """With no Fable routine, ROUTINE_FABLE is '' and so is a marker-less issue: they must not match."""
        block = FIRE.split(GATE, 1)[1].split("fire_routine=$marked", 1)[0]
        for cmp in ('[ "$marked" = "$ROUTINE_OPUS" ]', '[ "$marked" = "$ROUTINE_FABLE" ]'):
            line = next(ln for ln in block.splitlines() if cmp in ln)
            self.assertIn('[ -n "$ROUTINE_', line.split(cmp)[0])

    def test_without_the_routine_its_secret_is_never_read(self):
        self.assertIn("FIRE_TOKEN_OPUS: ${{ inputs.routine_opus_id != '' && secrets.fire_token_opus || '' }}", FIRE)
        self.assertIn("FIRE_TOKEN_FABLE: ${{ inputs.routine_fable_id != '' && secrets.fire_token_fable || '' }}", FIRE)
        for inp in ("routine_opus_id", "routine_fable_id"):
            self.assertRegex(TEMPLATE, inp + r":\n(?:        .*\n)*?        default: ''\n")

    def test_a_run_without_its_token_refuses_instead_of_falling_back(self):
        block = FIRE.split('if [ -n "$model" ]; then', 1)[1].split("fire_routine=$marked", 1)[0]
        self.assertIn('if [ -z "$want_token" ]; then', block)
        self.assertIn("react confused", block)
        self.assertIn("exit 1", block)

    def test_unreadable_comments_fire_nothing(self):
        self.assertIn("if ! marked=$(gh api --paginate", FIRE)
        after = FIRE.split("if ! marked=$(gh api --paginate", 1)[1]
        self.assertLess(after.index("react confused"), after.index("exit 1"))
        self.assertLess(after.index("exit 1"), after.index('case "$code" in') if 'case "$code" in' in after else len(after))

    def test_each_marker_is_trusted_from_its_own_author_only(self):
        self.assertIn('(.user.login == "github-actions[bot]" and ($first | test("^<!-- emirers-go-run ")))', FIRE)
        self.assertIn('(.user.login == $founder and ($first | test("^<!-- emirers-run ")))', FIRE)

    def test_comment_text_never_reaches_the_comparison_unvetted(self):
        """The id is limited to a safe charset and only ever compared with the configured id."""
        self.assertIn("routine=(?<r>[A-Za-z0-9_-]+)", FIRE)
        self.assertNotIn("eval", FIRE)

    @unittest.skipUnless(shutil.which("jq"), "jq not installed")
    def test_marker_naming_opus_or_fable_selects_it(self):
        self.assertEqual(marked((BOT, marker(OPUS))), OPUS)
        self.assertEqual(marked((BOT, marker(FABLE))), FABLE)
        self.assertEqual(marked((FOUNDER, dispatched(FABLE))), FABLE)
        self.assertEqual(marked((FOUNDER, dispatched(OPUS))), OPUS)

    @unittest.skipUnless(shutil.which("jq"), "jq not installed")
    def test_newest_marker_wins_across_both_kinds(self):
        self.assertEqual(marked((BOT, marker(OPUS)), (BOT, "🚀 other"), (BOT, marker(SONNET))), SONNET)
        self.assertEqual(marked((BOT, marker(SONNET)), (BOT, marker(OPUS))), OPUS)
        self.assertEqual(marked((FOUNDER, dispatched(FABLE)), (FOUNDER, "/go answer"), (BOT, marker(FABLE))), FABLE)
        self.assertEqual(marked((FOUNDER, dispatched(FABLE)), (BOT, marker(SONNET))), SONNET)
        self.assertEqual(marked((BOT, marker(SONNET)), (FOUNDER, dispatched(OPUS))), OPUS)

    @unittest.skipUnless(shutil.which("jq"), "jq not installed")
    def test_marker_naming_sonnet_or_without_the_field_or_absent_is_not_another_model(self):
        self.assertEqual(marked((BOT, marker(SONNET))), SONNET)
        self.assertEqual(marked((BOT, marker())), "")
        self.assertEqual(marked(), "")
        self.assertEqual(marked((BOT, "just a comment")), "")

    @unittest.skipUnless(shutil.which("jq"), "jq not installed")
    def test_nobody_else_can_steer_the_routine(self):
        """The agent (luvita-agents) cannot write either marker; the founder's login counts only for
        emirer's own marker, the Actions bot only for the /go one."""
        for who in ("luvita-agents", "github-actions", "copilot-pull-request-reviewer[bot]", "someone"):
            self.assertEqual(marked((who, marker(OPUS))), "", who)
            self.assertEqual(marked((who, dispatched(FABLE))), "", who)
        self.assertEqual(marked((BOT, dispatched(FABLE))), "")
        self.assertEqual(marked((BOT, marker(SONNET)), (FOUNDER, marker(OPUS))), SONNET)
        self.assertEqual(marked((FOUNDER, dispatched(SONNET)), ("luvita-agents", dispatched(FABLE))), SONNET)

    @unittest.skipUnless(shutil.which("jq"), "jq not installed")
    def test_only_the_first_line_of_a_comment_counts(self):
        self.assertEqual(marked((BOT, "quoted:\n" + marker(OPUS))), "")
        self.assertEqual(marked((BOT, "<!-- emirers-go-run -->\n routine=" + OPUS)), "")
        self.assertEqual(marked((FOUNDER, "my note\n" + dispatched(FABLE))), "")
        self.assertEqual(marked((FOUNDER, "<!-- emirers-run -->\nroutine=" + FABLE)), "")


if __name__ == "__main__":
    unittest.main()
