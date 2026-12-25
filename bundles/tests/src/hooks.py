"""What the tests unit adds to other units' points: the PR's check, the commit's tag lint, the status report."""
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
    """core:git-pre-commit: the staged tests' tags are right."""
    engine.bind(api)
    out = io.StringIO()
    try:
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
