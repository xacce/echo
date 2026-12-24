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
    job["id"] = upkeep.start(api, job["entries"], [job["validator"]], key=job["key"],
                             expected_commit=job["head"])
    store.write(FILE, json.dumps(state))


def chain(api, land):
    """The result names the endpoints. A dependency between them may itself be blocked."""
    # upkeep.result has validated this scan's picker, work and land token.
    # Its independent repair chain is outside the picker's ordinary task scope.
    with Store(api, readonly=True, scoped=False) as tasks:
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


def recover(api, store, state, dry):
    """Only an existing keyed task survives an interrupted submission."""
    pending = []
    for job in state["pending"]:
        if "id" not in job:
            with Store(api, readonly=True) as tasks:
                record = tasks.key_record(job["key"]) if tasks.exists else None
                if not record:
                    continue
                job["id"] = record[0]
            draft = upkeep.picker_result(api, job["id"], job["key"])["status"] == "draft"
            if draft and not dry:
                # The originating task may differ. Release exactly the keyed draft.
                flow.bind(api.of("matt-flow"))
                flow.tasks("release", str(job["id"]), "--key", job["key"])
        pending.append(job)
    state["pending"] = pending


def in_progress(api, state, answer):
    if answer["status"] in ("blocked", "dropped"):
        return False
    if "land" not in answer:
        return answer["status"] != "done"
    if answer["work_status"] in ("blocked", "dropped"):
        return False
    stopped, merge = chain(api, answer["land"])
    stopped |= answer["land_status"] in ("blocked", "dropped")
    if stopped and answer["work_status"] == "work":
        # Read this after observing the dropped tail. Retire sets the flag before
        # dropping anything, but the result publishes false verdicts only at done.
        with Store(api, readonly=True, scoped=False) as tasks:
            if tasks.get(answer["work"])["fields"].get("retiring"):
                return True
    if merge:
        history.repair(api.project.root, state, merge)
    return not stopped and answer["land_status"] != "done"


def reconcile(api, state, read, head):
    """Collect only keyed scan evidence and retain reservations until the chain settles."""
    results = []
    for job in state["pending"]:
        answer = upkeep.picker_result(api, job["id"], job["key"])
        results.append((job, answer, in_progress(api, state, answer)))
    # Map every intermediate blob, including a newer dev that a queued scan actually read.
    history.update(api.project.root, head, state, read)
    state["pending"] = []
    for job, answer, active in results:
        if active:
            state["pending"].append(job)
        commit = answer["commit"]
        if not commit or (active and commit == job["head"]):
            continue
        name = job["validator"]
        filtered = set() if active else set(answer["excluded"].get(name, ()))
        landed = answer.get("land_status") == "done"
        rows = [row for row in answer["outcomes"] if active or row["outcome"] in ("clean", "false")
                or (landed and row["outcome"] == "fixed") or row["path"] in filtered]
        if not rows:
            continue
        paths = history.tree(api.project.root, commit)
        version = job["version"]
        if not active:
            # Git can reconstruct local inputs but cannot restore an installed bundle.
            same_inputs = answer["set"] and answer["set"] == job.get("set") and commit == job["head"]
            if not same_inputs and answer["set"] == api.set.hash:
                version = validators.discover(api, commit, [name], paths)[0].version
            elif not same_inputs:
                continue
        seen = state["seen"].setdefault(name, {})
        job["scanned"] = []
        for row in rows:
            path = row["path"]
            if path not in paths:
                continue
            oid = paths[path]
            if path in filtered:
                exclusions_by_path = state.setdefault("excluded", {}).setdefault(name, {})
                prior = exclusions_by_path.get(path, {})
                scope = [oid, version]
                ranges = list(row["ranges"])
                if isinstance(prior, dict) and prior.get("scope") == scope:
                    ranges.extend(prior["ranges"])
                merged = []
                for a, b in sorted(ranges):
                    if merged and a <= merged[-1][1] + 1:
                        merged[-1][1] = max(b, merged[-1][1])
                    else:
                        merged.append([a, b])
                exclusions_by_path[path] = dict(scope=scope, ranges=merged)
                continue
            content = list(history.keys(state, path, oid, read(oid)))
            for a, b in row["ranges"]:
                if active:
                    job["scanned"].extend(content[a - 1:b])
                else:
                    for key in content[a - 1:b]:
                        seen.setdefault(key, {})[version] = state["turn"]


def schedule(api, store, dry):
    names = api.settings["validators"]
    if not names:
        return {"picks": [], "review": []}
    root = api.project.root
    head = history.dev_head(api)
    paths = history.tree(root, head)
    enabled = validators.discover(api, head, names, paths)
    state = load(store)
    recover(api, store, state, dry)
    with history.reader(root) as read:
        reconcile(api, state, read, head)
        picks, review = picker.pick(enabled, paths, read, state, api.settings["lines"])
    if not dry:
        state["review"] = review
        state["turn"] += 1
        for job in picks:
                job.update(head=head, key="upkeep-" + uuid.uuid4().hex, set=api.set.hash, guarded=True)
        state["pending"].extend(picks)
        store.write(FILE, json.dumps(state))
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
