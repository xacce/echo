"""Schedule one portion of dev for upkeep, or preview it without submitting tasks."""
import argparse
import json
import uuid

from echo.api import EchoError
from echo_ext.matt_flow import flow
from echo_ext.tasks.store import Store, TaskError
from echo_ext.upkeep_tasks import upkeep

from . import history, picker, validators

FILE = "state.json"


def load(store):
    try:
        return json.loads((store.path / FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return dict(pending=[], seen={}, repairs=[], turn=0)


def submit(api, store, state, job):
    job["id"] = upkeep.start(api, job["entries"], [job["validator"]], key=job["key"])
    store.write(FILE, json.dumps(state))


def chain(api, land):
    """The result names the endpoints. A dependency between them may itself be blocked."""
    with Store(api, readonly=True) as tasks:
        waiting, visited = {land}, set()
        commit = None
        while waiting:
            rows = tasks.briefs(waiting)
            visited.update(waiting)
            waiting = set()
            for row in rows:
                if row["status"] in ("blocked", "dropped"):
                    return True, None
                if row["id"] == land:
                    commit = row["fields"].get("merged_commit")
                waiting.update(set(row["deps"]) - visited)
    return False, commit


def reconcile(api, state, read):
    pending = []
    for job in state["pending"]:
        answer = upkeep.result(api, job["id"])
        failed = answer["status"] in ("blocked", "dropped")
        landed = answer.get("land_status") == "done"
        if "land" in answer:
            stopped, merge = chain(api, answer["land"])
            failed |= stopped or answer["work_status"] in ("blocked", "dropped") or answer["land_status"] in (
                "blocked", "dropped")
            if merge:
                history.repair(api.project.root, state, merge)
        if not failed and (answer["status"] != "done" or ("land" in answer and not landed)):
            pending.append(job)
            continue
        answered = [row for row in answer["outcomes"] if row["outcome"] in ("clean", "false")
                    or (landed and row["outcome"] == "fixed")]
        if not answer["commit"] or not answered:
            continue
        paths = history.tree(api.project.root, answer["commit"])
        name = job["validator"]
        version = job["version"]
        if answer["commit"] != job["head"]:
            # The scan slot may have got a newer dev than the picker.
            version = validators.discover(api, answer["commit"], [name], paths)[0].version
        seen = state["seen"].setdefault(name, {})
        for row in answered:
            if row["path"] not in paths:
                continue
            content = list(history.keys(read(paths[row["path"]])))
            for a, b in row["ranges"]:
                for key in content[a - 1:b]:
                    seen.setdefault(key, {})[version] = state["turn"]
    state["pending"] = pending


def schedule(api, store, dry):
    names = api.settings["validators"]
    if not names:
        return {"picks": [], "review": []}
    root = api.project.root
    head = history.dev_head(api)
    paths = history.tree(root, head)
    enabled = validators.discover(api, head, names, paths)
    state = load(store)
    picks = [job for job in state["pending"] if "id" not in job]
    if picks:
        # A retry finishes the interrupted portion without spending a second budget.
        head, review = state["head"], state["review"]
    else:
        with history.reader(root) as read:
            reconcile(api, state, read)
            history.update(root, head, state, read)
            picks, review = picker.pick(enabled, paths, read, state, api.settings["lines"])
        if not dry:
            state["review"] = review
            state["turn"] += 1
            for job in picks:
                job.update(head=head, key="upkeep-" + uuid.uuid4().hex)
            state["pending"].extend(picks)
            # Journal intent before creating anything. Retrying the same key recovers a stopped submission.
            store.write(FILE, json.dumps(state))
    if not dry:
        for job in picks:
            submit(api, store, state, job)
    return {"commit": head, "review": review, "picks": [
        {k: v for k, v in job.items() if k in ("validator", "entries", "why", "id")} for job in picks]}


def run(api, argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="show ranges and reasons without making tasks")
    args = parser.parse_args(argv)
    try:
        store = api.store("memory")
        with store.lock():
            report = schedule(api, store, args.dry_run)
    except (OSError, ValueError, TaskError, flow.FlowError) as exc:
        raise EchoError(str(exc)) from None
    if not report["picks"]:
        report["message"] = "Nothing to check"
    print(json.dumps(report, ensure_ascii=False))
    return 0
