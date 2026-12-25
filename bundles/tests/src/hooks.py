"""What the tests unit adds to other units' points: the PR's check, the commit's tag lint, the status report, and the
hand-in's links of the task and its new tests."""
import contextlib
import io

from . import engine


def before(api, payload) -> None:
    """pr:before: the task's tests passed at HEAD (`tests check --task --base BASE`); a refusal says what to run."""
    engine.bind(api)
    engine.BASE_REF = payload["base"]
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            c = engine.chosen("check", [], [], True, None, False)
            code = engine.cmd_check(c.tests, c.runs, ["--task", "--base", payload["base"]])
    except engine.TestsError as e:
        raise api.Refuse(f"tests: {e}")
    text = out.getvalue().strip()
    if code:
        raise api.Refuse(text)
    if text:  # passed, with what the reviewer should see (tests that became slower)
        print(text)


def lint(api, payload) -> None:
    """core:git-pre-commit: the staged tests' tags are right. Staged files the tests unit ignores (docs, echo's own
    data) change no test: the adapters are not listed for them."""
    engine.bind(api)
    out = io.StringIO()
    try:
        if engine.staged_ignored_only():
            return
        with contextlib.redirect_stdout(out):
            code = engine.cmd_lint(engine.discover(), staged=True)
    except engine.TestsError as e:
        raise api.Refuse(f"tests: {e}")
    if code:
        raise api.Refuse(out.getvalue().strip())


def report(api, payload) -> list[dict]:
    """versions:report: the tests at the dev and staging heads; a red dev ahead of staging holds the release."""
    engine.bind(api)
    return engine.report()


def hand_in(api, payload) -> None:
    """tasks:handed-in: the tests the task made are its own links from now on - its creator, the roots of the chains
    going that hold it, its areas, the commit it was handed in at and the branches of its chain labels (the base)
    (`owners record`, in the folder the hand-in runs in: the work's branch; one run elsewhere writes nothing and the
    finish's retry does it in the work folder). A failure is a warning of tasks' that says the link was not written and
    the hand-in stands."""
    engine.bind(api)
    try:
        engine.record_hand_in(payload)
    except engine.TestsError as e:
        raise api.EchoError(f"tests: the link of the task's new tests was not recorded; the hand-in stands: {e}")
