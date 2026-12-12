"""The project's branches: main (origin's HEAD, else main / master, else the checked out one), and the roles `dev`
and `staging` (settings of pr; empty: the main branch). The one place every unit reads them from; a caller passes
its own api (it requires pr)."""
import subprocess

ROLES = ("dev", "staging")


def _quiet(api, *args: str) -> str:
    return api.git(*args, check=False)


def origin_default(api) -> str:
    head = _quiet(api, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return head.split("/", 1)[1] if head else ""


def main(api) -> str:
    if origin_default(api):
        return origin_default(api)
    for name in ("main", "master"):
        if _quiet(api, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"):
            return name
    return _quiet(api, "branch", "--show-current")


def role(api, which: str) -> str:
    """The `dev` or `staging` branch. The name goes into git commands and `origin/NAME`: it is checked."""
    if which not in ROLES:
        raise api.EchoError(f"unknown branch role {which!r}")
    name = api.of("pr").settings[which]
    if not name:
        return main(api)
    if name != name.strip() or name.startswith(("-", "refs/", "origin/")) or "@{" in name or subprocess.run(
            ["git", "check-ref-format", "--branch", name], capture_output=True).returncode != 0:
        raise api.EchoError(f"pr setting {which} must be a branch name (no leading -, no refs/ or origin/), not {name!r}")
    return name


def has_origin(api) -> bool:
    return "origin" in api.git("remote", check=False).split()


def ref(api, name: str) -> str | None:
    """origin's branch when the clone has one (what the team sees), else the local branch; None without either."""
    for r, shown in ((f"refs/remotes/origin/{name}", f"origin/{name}"), (f"refs/heads/{name}", name)):
        if _quiet(api, "rev-parse", "--verify", "--quiet", r):
            return shown
    return None


def fetch(api, name: str, which: str = "dev") -> str:
    """Fetches `name` from origin and returns `origin/NAME`; says what to do when origin lacks it."""
    if not _quiet(api, "ls-remote", "--heads", "origin", name):
        start = f"origin/{origin_default(api) or '<the main branch>'}"
        raise api.EchoError(f"the {which} branch '{name}' (pr setting {which}) is not on origin: "
                            f"`git fetch origin && git push origin {start}:refs/heads/{name}` creates it")
    api.git("fetch", "-q", "origin", name)
    return f"origin/{name}"


def base(api, fetch_it: bool = True) -> str:
    """What branches start from and PRs go into by default: the dev branch (origin's copy when there is origin)."""
    dev = role(api, "dev")
    if not has_origin(api):
        return dev
    return fetch(api, dev) if fetch_it else f"origin/{dev}"
