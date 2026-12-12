"""Which GitHub account `gh` acts as: pr's setting gh_user (the project's, or the machine's). Every gh call, and the
push of `pr open`, gets GH_TOKEN of that account (`gh auth token -u NAME`); the account gh has active for the user is
not touched. Empty: gh as it is. A caller passes its own api (it requires pr)."""
import os
import subprocess


def env(api) -> dict:
    """The environment for gh (and for a push through gh's credentials) as the project's account."""
    user = api.of("pr").settings["gh_user"]
    if not user:
        return dict(os.environ)
    r = subprocess.run([*api.gh(), "auth", "token", "-u", user], cwd=api.project.root, capture_output=True,
                       text=True, encoding="utf-8")
    token = r.stdout.strip()
    if r.returncode != 0 or not token:
        raise api.EchoError(f"gh: account {user} (pr setting gh_user) is not logged in: `gh auth login`, then "
                            f"`gh auth token -u {user}` must print its token (gh 2.40+)\n{(r.stderr or r.stdout).strip()}")
    return {**os.environ, "GH_TOKEN": token}


def run(api, *args: str, env_: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([*api.gh(), *args], cwd=api.project.root, capture_output=True, text=True, encoding="utf-8",
                          env=env_ if env_ is not None else env(api))
