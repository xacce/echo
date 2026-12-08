"""Areas and tags: the core keeps the dictionaries and their descriptions. Every change is journaled and runs
`echo:dictionary-changed` (args: `area|tag add|describe|remove NAME`), so installed bundles follow it (the
catalog rebuilds its index and drops the knowledge of a removed area or tag)."""
from . import triggers
from .errors import EchoError, check_name, has_cyrillic
from .gitinfo import head_sha_or_none as head_sha
from .history import append_event
from .project import DESC_LIMIT, parent

EVENT = "echo:dictionary-changed"


def check_description(description: str) -> str:
    description = " ".join(description.split())
    if not description:
        raise EchoError("description is empty")
    if has_cyrillic(description):
        raise EchoError("description has cyrillic")
    if len(description) > DESC_LIMIT:
        raise EchoError(f"description {len(description)} > {DESC_LIMIT} chars")
    return description


def dictionary(project, kind: str):
    return project.areas() if kind == "area" else project.tags()


def notify(project, kind: str, action: str, name: str, ref: str | None = None) -> None:
    errors = triggers.run(project, EVENT, [kind, action, name] + ([f"--ref={ref}"] if ref else []))
    if errors:
        raise EchoError(f"{kind} {name}: {action} is saved, but {EVENT} failed:\n" + "\n".join(errors))


def _dict_add(project, kind: str, name: str, description: str, ref: str | None, events: bool) -> None:
    check_name(name, kind)
    description = check_description(description)
    d = dictionary(project, kind)
    if d.is_active(name):
        raise EchoError(f"{kind} {name!r} already exists")
    if kind == "area" and parent(name) and not d.is_active(parent(name)):
        raise EchoError(f"area {name!r} needs its parent: add area {parent(name)!r} first")
    append_event(project, f"{kind}_added", head_sha(project.root), name=name, description=description, ref=ref)
    d.add(name, description)
    d.save()
    if events:
        notify(project, kind, "add", name, ref)


def area_add(project, name: str, description: str, ref: str | None = None, events: bool = True) -> None:
    _dict_add(project, "area", name, description, ref, events)


def tag_add(project, name: str, description: str, ref: str | None = None, events: bool = True) -> None:
    _dict_add(project, "tag", name, description, ref, events)


def describe(project, kind: str, name: str, description: str, ref: str | None = None, events: bool = True) -> None:
    description = check_description(description)
    d = dictionary(project, kind)
    if not d.is_active(name):
        raise EchoError(f"unknown {kind} {name!r}")
    append_event(project, f"{kind}_described", head_sha(project.root), name=name, old=d.description(name),
                 new=description, ref=ref)
    d.add(name, description)
    d.save()
    if events:
        notify(project, kind, "describe", name, ref)


def _dict_remove(project, kind: str, name: str, ref: str | None, events: bool) -> None:
    """An area goes with its whole subtree, deepest first: one event and one notification per area."""
    d = dictionary(project, kind)
    if not d.is_active(name):
        raise EchoError(f"unknown {kind} {name!r}")
    names = (d.subtree(name) if kind == "area" else []) + [name]
    sha = head_sha(project.root)
    for n in names:
        append_event(project, f"{kind}_marked_removed", sha, name=n, ref=ref)
        d.mark_removed(n)
    d.save()
    if events:
        for n in names:
            notify(project, kind, "remove", n, ref)


def area_remove(project, name: str, ref: str | None = None, events: bool = True) -> None:
    _dict_remove(project, "area", name, ref, events)


def tag_remove(project, name: str, ref: str | None = None, events: bool = True) -> None:
    _dict_remove(project, "tag", name, ref, events)


def orphans(project) -> list[str]:
    """Areas whose parent is not active (made before areas nested). They work; `migrate` asks to fix them."""
    areas = project.areas()
    return [f"area {a!r} has no parent area {parent(a)!r}: add it (`python _echo/echo.py area add {parent(a)} "
            f"\"...\"`) or move the area's knowledge to a name without dots"
            for a in areas.active if parent(a) and not areas.is_active(parent(a))]


def problems(project) -> list[str]:
    """Every area and tag has a description within the limit."""
    errs = []
    for kind in ("area", "tag"):
        d = dictionary(project, kind)
        for n in d.active:
            desc = d.description(n)
            if not desc:
                errs.append(f"{kind} {n!r} has no description: run `python _echo/echo.py {kind} describe {n} \"...\"`")
            elif len(desc) > DESC_LIMIT:
                errs.append(f"{kind} {n!r}: description {len(desc)} > {DESC_LIMIT} chars")
    return errs
