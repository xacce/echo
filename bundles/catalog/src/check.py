"""catalog's checks. core:check: the catalog of the set (names, files, limits, skills, bindings) and no CLAUDE.md /
AGENTS.md below the project's root (their rules belong in knowledge; `nested_ignore` keeps one). core:git-pre-commit:
an agent's commit does not change the project's knowledge, areas, tags or skills; it proposes a hint."""
import fnmatch
from pathlib import PurePosixPath

from echo_ext.agents.session import AGENT_FILES, is_agent

from .catalog import Catalog
from .index import CMD

GUARDED = tuple(f"_echo/local/{d}/" for d in ("knowledge", "areas", "tags", "catalog-skills"))


def nested_agent_files(api) -> list[str]:
    """CLAUDE.md / AGENTS.md below the root, tracked or not (ignored ones, submodules and nested repositories are
    not listed by git)."""
    out = api.git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
    patterns = api.settings["nested_ignore"]
    found = set()
    for f in out.split("\0"):
        p = PurePosixPath(f)
        if p.name in AGENT_FILES and len(p.parts) > 1 and (api.project.root / f).is_file() \
                and not any(fnmatch.fnmatch(f, pat) for pat in patterns):
            found.add(f)
    return sorted(found)


def check(api, payload) -> None:
    errs = Catalog(api).problems()
    nested = nested_agent_files(api)
    if nested:
        errs.append(f"nested {'/'.join(AGENT_FILES)}: {', '.join(nested)}: move their rules into knowledge "
                    f"(`{CMD} set`, areas and tags with the user's consent) and delete them, or keep one with a glob "
                    "in catalog's setting nested_ignore")
    if errs:
        raise api.Refuse("\n".join(errs))


def _blob(api, spec: str) -> str:
    return api.git("rev-parse", "-q", "--verify", spec, check=False)


def guard(api, payload) -> None:
    if not is_agent():
        return
    changed = api.git("diff", "--cached", "--name-only", "--diff-filter=ACMRD", "HEAD", "--", *GUARDED,
                      check=False).splitlines()
    merge = "MERGE_HEAD" if _blob(api, "MERGE_HEAD") else ""
    bad = [f for f in changed if not (merge and _blob(api, f":{f}") == _blob(api, f"{merge}:{f}"))]
    if bad:
        raise api.Refuse("agents do not change the project's knowledge, areas, tags or skills; propose the rule: "
                         f"`{CMD} hint add [--area A] [--tag T] \"text\"`; put back: "
                         + "; ".join(f"git restore --staged --worktree --source=HEAD -- {f}" for f in bad))
