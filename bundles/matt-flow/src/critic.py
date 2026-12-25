"""The critic: the first task of a chain (the setting `critic`, the plan's own `critic` before it). Every work task depends on it, so nothing is
built before it is done. Its agent reads the user's words, the plan and the code, and rewrites the plan's tasks
(prompts/critic.md): `matt-flow critique TASK --out FILE` writes the plan as it is, `matt-flow critique TASK FILE`
hands the rewritten one in. That file is checked whole and refused with every problem named; an accepted one is the
field `critique` of the task. Its finish applies it: titles, texts, tags, tests, exclusion keys and `after` of the
tasks that have not started, tasks added, tasks dropped with the reason. A finish that was cut runs again to the same
end: a task it adds has an add key, everything else is set to what the plan says.

Fields: chain, chain_tasks {key: {work, check, tests}}, chain_end (written by `plan`, the first kept up here), slot,
critique (accepted, not applied yet), critique_applied, critique_rounds, chain_modes (static chains made dynamic
while tasks are added, set back after).
Not the critic's: `unit`, the chain's name, priorities (a task it adds takes the chain's), the tests given to the plan
(each stays with a task unless that task is dropped)."""
import json
import os
import re
from pathlib import Path

from echo_ext.tasks.exclusion import keys_of

from . import flow

PROMPT = Path(__file__).resolve().parent / "prompts" / "critic.md"  # critic-full.md compressed: change that one first
TYPE = flow.CRITIC_TYPE
PENDING = ("draft", "open")  # a work task not started: the critic may still change it
MAX_ROUNDS = 3  # handed in without a plan or a report this often: blocked
REQUIRED = ("key", "title", "model_tag", "body")
TEXTS = ("title", "body", "model_tag", "test_wishes")
LISTS = ("agent_tags", "after", "tests")
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,59}")


# --- the plan as it is ---

def chain_plan(task: dict) -> tuple[list[dict], dict[str, str]]:
    """The plan's tasks not started yet, in the plan file's shape, and the others {key: status}."""
    made = task["fields"].get("chain_tasks") or {}
    key_of = {ids["tests"]: k for k, ids in made.items()}
    items, others = [], {}
    for key, ids in made.items():
        work = flow.tasks("show", str(ids["work"]), "--all")
        if work["status"] not in PENDING:
            others[key] = work["status"]
            continue
        f = work["fields"]
        item = {"key": key, "title": work["title"], "model_tag": f.get("model_tag", ""),
                "agent_tags": f.get("agent_tags") or [], "body": flow.section(work, "description"),
                "test_wishes": flow.section(work, "test wishes"),
                "after": sorted(key_of[d] for d in work["deps"] if d in key_of), "tests": f.get("repair_tests") or [],
                "exclusive": keys_of(f.get("exclusive") or []), "priority": f.get("priority", 0)}
        items.append({k: v for k, v in item.items() if v or k in REQUIRED})
    return items, others


# --- the rewritten plan ---

def shape(p: dict) -> list[str]:
    """What of the file is not a plan at all: checked before anything reads it."""
    bad = [f"unknown field {k!r}: the file holds \"tasks\" and \"dropped\"" for k in p if k not in ("tasks", "dropped")]
    if not isinstance(p.get("tasks"), list) or not all(isinstance(t, dict) for t in p["tasks"]):
        return [*bad, '"tasks" must be a list of objects']
    dropped = p.get("dropped", {})
    if not isinstance(dropped, dict) or not all(isinstance(v, str) and v.strip() for v in dropped.values()):
        bad.append('"dropped" must be {"key": "why it is dropped"}')
    known = {*TEXTS, *LISTS, "key", "exclusive", "priority"}
    for n, t in enumerate(p["tasks"], 1):
        what = f"task {t['key']!r}" if isinstance(t.get("key"), str) else f"task number {n}"
        bad += [f"{what}: unknown field {k!r}" for k in t if k not in known]
        bad += [f"{what}: {k!r} is missing or empty" for k in REQUIRED if not str(t.get(k) or "").strip()]
        bad += [f"{what}: {k!r} must be a text" for k in ("key", *TEXTS) if k in t and not isinstance(t[k], str)]
        bad += [f"{what}: {k!r} must be a list of texts" for k in LISTS
                if k in t and not (isinstance(t[k], list) and all(isinstance(v, str) and v.strip() for v in t[k]))]
    return bad


def problems(task: dict, p: dict) -> list[str]:
    """Everything wrong with the rewritten plan `p` of the critic `task`; empty: it can be applied."""
    bad = shape(p)
    if bad:
        return bad
    items, dropped = p["tasks"], p.get("dropped", {})
    before, others = chain_plan(task)
    old = {t["key"]: t for t in before}
    keys = {t["key"] for t in items}
    if not items and not others:
        bad.append("no task is left: when nothing of this plan should be built, move your task to blocked and say why")
    for k in old:
        if k not in keys and k not in dropped:
            bad.append(f"task {k!r} is in neither \"tasks\" nor \"dropped\"")
    for k in dropped:
        if k in keys:
            bad.append(f"task {k!r} is in both \"tasks\" and \"dropped\"")
        elif k not in old:
            bad.append(f"\"dropped\" names {k!r}: no task of the plan that has not started")
    model_tags = {*flow.LEVELS, *(t["model_tag"] for t in before)}
    agent_tags = {a for t in before for a in t.get("agent_tags", [])}
    given = {i for t in before for i in t.get("tests", [])}
    owner: dict[str, str] = {}
    for t in items:
        k, was = t["key"], old.get(t["key"])
        if k in others:
            bad.append(f"task {k!r} is {others[k]}: it cannot be changed any more, leave it out (an `after` may name it)")
        elif was is None and not KEY.fullmatch(k):
            bad.append(f"task {k!r}: a new key is letters, digits, `.`, `_`, `-`, up to 60")
        if was is None and t["title"].startswith("-"):
            bad.append(f"task {k!r}: a title must not begin with `-`")
        if t["model_tag"] not in model_tags:
            bad.append(f"task {k!r}: model_tag {t['model_tag']!r} is none of {', '.join(sorted(model_tags))}")
        for a in t.get("agent_tags", []):
            if a not in agent_tags:
                bad.append(f"task {k!r}: agent tag {a!r} is not one the plan uses")
        if "priority" in t and t["priority"] != (was or {}).get("priority", 0):
            bad.append(f"task {k!r}: priorities are the user's: leave `priority` as it was, or out")
        for i in t.get("tests", []):
            if i not in given:
                bad.append(f"task {k!r}: `tests` names {i}, which the plan gives to no task (new tests go to "
                           "`test_wishes` or the body)")
            elif i in owner:
                bad.append(f"test {i} is given to both {owner[i]!r} and {k!r}")
            owner[i] = k
    lost = sorted(given - set(owner) - {i for k in dropped for i in old.get(k, {}).get("tests", [])})
    if lost:
        bad.append(f"`tests` lost from the plan: {', '.join(lost)}")
    if not bad:
        try:
            flow.check_items(items, known={k for k, status in others.items() if status != "dropped"})
        except flow.FlowError as e:
            bad.append(str(e))
    return bad


def of_run(tid: str) -> dict:
    """The critic task `tid`; from a task's run only its own."""
    scope = os.environ.get(flow.SCOPE_ENV)
    if scope and scope != tid:
        raise flow.FlowError(f"you work on task #{scope}, not #{tid}")
    task = flow.tasks("show", tid)
    if task["type"] != TYPE:
        raise flow.FlowError(f"#{tid} is not a critic task")
    return task


def write_plan(tid: str, out: Path) -> None:
    """The plan as it is (an accepted critique not applied yet: that one) into the file `out`."""
    task = of_run(tid)
    plan = task["fields"].get("critique") or {"tasks": chain_plan(task)[0], "dropped": {}}
    try:
        out.write_text(json.dumps(plan, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    except OSError as e:
        raise flow.FlowError(f"the plan is not written into {out}: {e.strerror or e}") from None
    print(f"#{tid}: the plan is in {out}: {len(plan['tasks'])} task(s)")


def critique(tid: str, path: Path) -> None:
    """The rewritten plan handed in: refused with every problem, or kept for the finish."""
    task = of_run(tid)
    if task["status"] in ("done", "dropped"):
        raise flow.FlowError(f"#{tid} is {task['status']}: its plan was applied")
    p = flow.read_json(path, "critique file")
    bad = problems(task, p)
    if bad:
        raise flow.FlowError("the plan is refused, nothing changed:\n" + "\n".join(f"- {b}" for b in bad))
    flow.set_field_file(task, "critique", {"tasks": p["tasks"], "dropped": p.get("dropped", {})})
    print(f"#{tid}: the plan is accepted: {len(p['tasks'])} task(s), {len(p.get('dropped', {}))} dropped; it is "
          "applied when your task is done")


# --- the steps ---

def critic_input(task: dict, cwd: Path) -> str:
    tid, run = task["id"], f"{flow.CLIENT} tasks"
    items, others = chain_plan(task)
    text = (f"{PROMPT.read_text(encoding='utf-8').rstrip()}\n\n"
            "## Commands\n"
            f"- your task: #{tid}; your folder: {cwd} (from {task['fields']['chain']}; thrown away after you)\n"
            f"- the plan into a file to edit: `{flow.CLIENT} matt-flow critique {tid} --out FILE`\n"
            f"- the rewritten plan in: `{flow.CLIENT} matt-flow critique {tid} FILE`; refused: fix every line it names, "
            "send it again\n"
            f"- the report: `{run} section {tid} result \"...\"` (`--from-file FILE` for a long one)\n"
            f"- the end, after both: `{run} move {tid} done`; cannot go on: `{run} move {tid} blocked --reason \"...\"`\n"
            "- FILE is outside the folder; UTF-8\n")
    for name in ("request", "unit"):
        if flow.section(task, name):
            text += f"\n## {name}\n{flow.section(task, name).rstrip()}\n"
    if others:
        text += ("\n## Tasks already started (not yours to change)\n"
                 + "\n".join(f"- {k}: {status}" for k, status in others.items()) + "\n")
    text += ("\n## The plan\n```json\n" + json.dumps({"tasks": items, "dropped": {}}, ensure_ascii=False, indent=1)
             + "\n```\n")
    for s in task["sections"]:
        if s["name"] not in ("description", "request", "unit", "result"):
            text += f"\n## {s['name']}\n{s['text'].rstrip()}\n"
    return text


def prepare_critic(data: dict) -> dict:
    task = data["task"]
    chain = task["fields"].get("chain")
    if not chain:
        return {}
    if not task["fields"].get("chain_tasks"):
        raise flow.FlowError(f"#{task['id']} names no tasks (field chain_tasks): a critic is made by `matt-flow plan`")
    flow.ensure_chain(chain)
    cwd = flow.slot_for(f"t{task['id']}", f"task/{task['id']}", chain)
    if isinstance(cwd, str):
        return {"wait": cwd}
    flow.set_field(task, "slot", str(cwd))
    if data.get("resume"):
        return {"cwd": str(cwd), "env": flow.slot_env(cwd)}
    if "critique_applied" in task["fields"]:  # opened again after it was done: a new round of its own
        flow.tasks("field", str(task["id"]), "critique_applied", "--remove")
    return {"cwd": str(cwd), "env": flow.slot_env(cwd), "input": critic_input(task, cwd)}


def finish_critic(data: dict) -> None:
    task = flow.tasks("show", str(data["task"]["id"]))
    f, tid = task["fields"], str(task["id"])
    if not flow.handed(task) or not f.get("chain"):
        return
    if "critique" not in f and f.get("critique_applied"):
        return  # a finish run again after its last write
    missing = ([f"no plan was handed in: `{flow.CLIENT} matt-flow critique {tid} FILE` (an unchanged plan too: it says "
                "you stand behind it)"] if "critique" not in f else [])
    if not flow.section(task, "result").strip():
        missing.append(f"no report: `{flow.CLIENT} tasks section {tid} result \"...\"`")
    if missing:
        if flow.round_up(task, "critique_rounds", MAX_ROUNDS)[1]:
            flow.block(task, f"handed in {MAX_ROUNDS} times without its plan or report")
        else:
            flow.send_back(task["id"], "hand-in", "Not done yet:\n" + "\n".join(f"- {m}" for m in missing)
                           + "\nThen move the task to done again.")
        return
    flow.settled(task, "hand-in")
    if "critique_rounds" in f:  # handed in whole: a critic opened again counts from the start
        flow.tasks("field", tid, "critique_rounds", "--remove")
    apply(task, f["critique"])
    free(task)
    flow.set_field(task, "critique_applied", True)
    flow.tasks("field", tid, "critique", "--remove")  # last: until then a finish cut short applies it again


def free(task: dict) -> None:
    """The critic's folder given back, whatever is in it (nothing of it is kept), and its branch deleted."""
    slot, branch, tid = task["fields"].get("slot"), f"task/{task['id']}", str(task["id"])
    if slot:
        r = flow.release_slot(slot, "--expect-task", f"t{tid}", "--expect-branch", branch)
        if r.returncode not in (0, 3):  # 3: not its reservation any more
            raise flow.FlowError(f"the critic's slot {slot} is not freed: {(r.stdout + r.stderr).strip()}")
        flow.tasks("field", tid, "slot", "--remove")
    flow.git("branch", "-D", branch, cwd=flow.root(), check=False)


# --- the plan applied ---

def rewrite(ids: dict, work: dict, item: dict) -> None:
    """The three tasks of one plan task as `item` says; only what differs is written, each task judged by itself: a
    finish cut between two of them leaves the first one right and the others not."""
    keys = flow.plan_keys(item, f"task {item['key']!r}")
    for kind, prefix in (("work", ""), ("check", "Owner check: "), ("tests", "Tests: ")):
        t = work if kind == "work" else flow.tasks("show", str(ids[kind]))
        if t["title"] != prefix + item["title"]:
            flow.tasks("edit", str(ids[kind]), f"--title={prefix}{item['title']}")
        if keys_of(t["fields"].get("exclusive") or []) != keys:
            flow.tasks("field", str(ids[kind]), "exclusive", *([json.dumps(keys)] if keys else ["--remove"]))
    if flow.section(work, "description") != item["body"]:
        flow.set_text(ids["work"], "description", item["body"])
    wishes = item.get("test_wishes", "")
    if flow.section(work, "test wishes") != wishes:
        if wishes.strip():
            flow.set_text(ids["work"], "test wishes", wishes, "--opens-at", "done")
        else:
            flow.tasks("section", str(ids["work"]), "test wishes", "--remove")
    f = work["fields"]
    if f.get("model_tag") != item["model_tag"]:
        flow.set_field(work, "model_tag", item["model_tag"])
    if (f.get("agent_tags") or []) != item.get("agent_tags", []):
        flow.set_field(work, "agent_tags", item.get("agent_tags", []))
    if (f.get("repair_tests") or []) != item.get("tests", []):
        if item.get("tests"):
            flow.set_field_file(work, "repair_tests", item["tests"])
        else:
            flow.tasks("field", str(ids["work"]), "repair_tests", "--remove")


def apply(task: dict, plan: dict) -> None:
    """The chain's tasks as `plan` says. First what a static chain allows (links and tasks taken away, texts and
    fields), then, when there is any, what only a dynamic one takes: new tasks, new links."""
    tid, chain, end = task["id"], task["fields"]["chain"], task["fields"]["chain_end"]
    made = dict(task["fields"]["chain_tasks"])
    items = {t["key"]: t for t in plan["tasks"]}
    works = {k: flow.tasks("show", str(ids["work"]), "--all") for k, ids in made.items()}
    pending = [k for k in items if k in made and works[k]["status"] in PENDING]
    gone = [k for k in plan["dropped"] if k in made and works[k]["status"] in (*PENDING, "dropped")]
    ours = {ids["tests"] for ids in made.values()}

    def wanted(key: str) -> list[int]:
        return [tid, *(made[k]["tests"] for k in items[key].get("after", []))]

    for k in pending:  # every old link first: a new order may turn two tasks around
        keep = {made[a]["tests"] for a in items[k].get("after", []) if a in made}
        for d in works[k]["deps"]:
            if d in ours and d not in keep:
                flow.tasks("dep", str(made[k]["work"]), str(d), "--remove")
    end_deps = set(flow.tasks("show", str(end))["deps"])
    for k in gone:
        if made[k]["tests"] in end_deps:
            flow.tasks("dep", str(end), str(made[k]["tests"]), "--remove")
        for kind in ("tests", "check", "work"):
            if flow.tasks("show", str(made[k][kind]))["status"] != "dropped":
                flow.tasks("move", str(made[k][kind]), "dropped", "--reason",
                           f"the critic (#{tid}): {plan['dropped'][k]}"[:500])
    for k in pending:
        rewrite(made[k], works[k], items[k])

    new = [k for k in flow.check_items(plan["tasks"], known=set(made)) if k not in made]
    links = [k for k in pending if set(wanted_known(made, items[k])) - set(works[k]["deps"])]
    unlinked = [k for k in items if k in made and k in pending and made[k]["tests"] not in end_deps]
    if not (new or links or unlinked or task["fields"].get("chain_modes")):
        return
    unit, prio = flow.section(task, "unit"), task["fields"].get("priority", 0)
    with_mode(task)
    try:
        for k in new:
            made[k] = flow.make_item(items[k], chain, unit, prio, wanted(k), flow.plan_args(task["fields"]),
                                     key=f"critic-{tid}-{k}")
            flow.set_field(task, "chain_tasks", made)
        for k in pending:
            for d in wanted(k):
                if d not in works[k]["deps"]:
                    flow.tasks("dep", str(made[k]["work"]), str(d))
        for k in (*pending, *new):
            if made[k]["tests"] not in end_deps:
                flow.tasks("dep", str(end), str(made[k]["tests"]))
    finally:
        modes_back(task)


def wanted_known(made: dict, item: dict) -> list[int]:
    return [made[k]["tests"] for k in item.get("after", []) if k in made]


def with_mode(task: dict) -> None:
    """The static chains holding the critic made dynamic; which ones is written down first, so a finish cut short
    sets them back when it runs again."""
    modes = task["fields"].get("chain_modes") or []
    held = [c["root"] for c in flow.tasks("chains") or [] if task["id"] in c["tasks"] and c["mode"] == "static"]
    flow.set_field(task, "chain_modes", sorted({*modes, *held}))
    for r in held:
        flow.tasks("chain", str(r), "dynamic")


def modes_back(task: dict) -> None:
    for r in task["fields"].get("chain_modes") or []:
        flow.tasks("chain", str(r), "static")
    flow.tasks("field", str(task["id"]), "chain_modes", "--remove")
    task["fields"].pop("chain_modes", None)
