"""Submit a selection with an optional expected commit and read its scan result."""
import json
import os
import re
import subprocess
import uuid
from pathlib import Path

from echo.api import EchoError
from echo_ext.gates import gates
from echo_ext.matt_flow import flow
from echo_ext.pr import pr
from echo_ext.slots import slots
from echo_ext.tasks.store import SCOPE_ENV, Store

from . import checks

TAG = "Upkeep"
PRIORITY = -5
SCAN = "upkeep-scan"
FIX = "upkeep-fix"


def start(api, entries, validators, *, key=None, expected_commit=None):
    """Submit one independent, low-priority scan. A picker's stable key makes submission retryable."""
    selection = checks.request(entries, validators)
    if expected_commit is not None:
        if not isinstance(expected_commit, str) or not re.fullmatch(
                r"[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?", expected_commit):
            raise EchoError("expected_commit must be a full Git commit id")
        selection["expected_commit"] = api.git("rev-parse", "--verify", expected_commit + "^{commit}")
    if not slots.Slots(api).tag_slots.get(TAG):
        raise EchoError(f"no slot has the tag {TAG}. Assign it in configure.slots.tags")
    flow.bind(api.of("matt-flow"))
    keyed = ["--key", key] if key is not None else []
    # Independent scans must not join (or extend) the picker's own released chain.
    caller = os.environ.get(SCOPE_ENV)
    owner = ["--field", f"upkeep_picker={int(caller)}"] if caller else []
    path = flow.temp_text(json.dumps(selection))
    try:
        added = flow.tasks("add", "Check upkeep entries", "--type", SCAN, "--field-file", f"selection={path}",
                           "--field", f"priority={PRIORITY}", "--field", f"matt_flow_slot_tag={TAG}", *owner, *keyed)
    finally:
        path.unlink(missing_ok=True)
    tid = added["id"]
    if added.get("new", True) or flow.tasks("show", str(tid))["status"] == "draft":
        flow.tasks("release", str(tid), *keyed)
    return tid


def result(api, tid):
    return _result(api, tid, None)


def picker_result(api, tid, key):
    """Only reconciliation evidence for a clone picker holding its submission key."""
    if api.unit.name != "upkeep" or not isinstance(key, str) or not re.fullmatch("upkeep-[0-9a-f]{32}", key):
        raise EchoError("expected an upkeep picker key")
    return _result(api, tid, key)


def _result(api, tid, key):
    with Store(api, readonly=True, scoped=False) as store:
        if not store.exists:
            raise EchoError(f"no upkeep scan #{tid}")
        if key is not None:
            record = store.key_record(key)
            if not record or record[0] != tid:
                raise EchoError("upkeep submission key does not match the scan")
        scan = store.get(tid)
        caller = os.environ.get(SCOPE_ENV)
        if key is None and caller and scan["fields"].get("upkeep_picker") != int(caller):
            # Other readers still need ordinary task visibility.
            with Store(api, readonly=True) as scoped:
                scoped.get(tid)
        if scan["type"] != SCAN:
            raise EchoError(f"#{tid} is not an upkeep scan")
        fields = scan["fields"]
        plan = fields.get("plan")
        answer = {"id": tid, "status": scan["status"], "commit": fields.get("commit")}
        proof = None
        unchecked = []
        additional = []
        if plan:
            work = store.get(plan["tasks"]["fix"]["work"])
            land = store.get(plan["land"])
            if (work["type"] != FIX or work["fields"].get("scan") != tid or land["type"] != "land"
                    or not fields.get("token") or any(t["fields"].get("plan_token") != fields["token"]
                                                      for t in (work, land))):
                raise EchoError(f"unrelated repair plan for scan #{tid}")
            answer.update(work=work["id"], work_status=work["status"], chain=plan["chain"],
                          land=land["id"], land_status=land["status"])
            if work["status"] == "done":
                proof = work["fields"].get("verified")
            answer["result"] = flow.section(work, "result")
            if proof:
                answer["false"] = proof["false"]
                answer["fixed"] = proof.get("fixed", [])
            additional = work["fields"].get("additional", [])
            unchecked = work["fields"].get("unchecked", [])
        doc = fields.get("scan")
        if doc and doc.get("stale"):
            answer.update(stale=True, commit=None)
            doc = None
        if doc and additional:
            doc = {**doc, "violations": doc["violations"] + additional}
        answer["unchecked"] = (doc["unchecked"] if doc else []) + unchecked
        answer["outcomes"] = checks.outcomes(fields["selection"], doc, proof, answer["unchecked"])
        if key is not None:
            summary = {k: answer[k] for k in ("id", "status", "commit", "work", "work_status", "land",
                                             "land_status") if k in answer}
            summary["set"] = (doc or {}).get("validator_set")
            summary["excluded"] = {}
            if doc and scan["status"] == "done" and not answer["unchecked"]:
                paths = {entry["path"] for entry in doc["entries"]}
                summary["excluded"] = {name: sorted(paths - set(covered))
                                       for name, covered in doc.get("coverage", {}).items()}
            summary["outcomes"] = [{k: row.get(k) for k in ("path", "ranges", "outcome")}
                                   for row in answer["outcomes"]]
            return summary
        return answer


def scan_branch(task):
    return f"upkeep/{task['id']}-{task['fields']['token'][:12]}"


def prepare(task):
    if task["fields"].get("plan"):
        return {"cwd": str(flow.root()), "input": SCAN}
    tid = task["id"]
    if "token" not in task["fields"]:
        flow.set_field(task, "token", uuid.uuid4().hex)
    cwd = flow.slot_for(f"upkeep{tid}", scan_branch(task), flow.dev_branch())
    if isinstance(cwd, str):
        return {"wait": cwd}
    flow.set_field(task, "slot", str(cwd))
    # Stay in the main checkout so the session can give the slot back before releasing the work.
    return {"cwd": str(flow.root()), "input": SCAN}


def release(cwd, owner, branch, commit):
    r = flow.release_slot(str(cwd), "--expect-task", owner, "--expect-branch", branch)
    if r.returncode not in (0, 3):
        raise flow.FlowError(f"could not release {owner}: {r.stderr or r.stdout}")
    if commit and not flow.worktree_of(branch) and flow.local_ref(f"refs/heads/{branch}", flow.root())[0] == commit:
        flow.git("update-ref", "-d", f"refs/heads/{branch}", commit, cwd=flow.root())


def describe(findings):
    return "\n".join(f"{i}. {json.dumps(v, ensure_ascii=False)}" for i, v in enumerate(findings, 1))


def make_plan(task, doc, commit):
    tid = task["id"]
    fields = task["fields"]
    token = fields["token"]
    name = f"upkeep-{tid}-{token[:12]}"
    # A stop during flow.plan may have left only part of the graph. Never touch another pick's drafts.
    for draft in flow.tasks("list", "--label", f"chain:{name}"):
        if draft["status"] == "draft" and draft["fields"].get("plan_token") == token:
            flow.tasks("move", str(draft["id"]), "dropped", "--reason", "retry incomplete upkeep plan")
    title = f"Fix upkeep findings from #{tid}"
    body = (f"Fix every finding at {commit}, whatever its grade. Follow each validator's guidance (why). "
            "Fix the cause. Never suppress a rule or edit code to hide a false positive. For each false positive "
            "prove it in a separate line of your result section in the form 'false N: evidence', using its number "
            "below. After committing and writing the result, run "
            f"{flow.CLIENT} upkeep-tasks check ID (your work task id). It reruns the same validators including "
            "every changed file. Fix any remaining violations and repeat until clean before handing in.\n"
            + describe(doc["violations"]))
    plan = {"name": name, "title": title, "token": token, "priority": PRIORITY, "critic": False,
            "unit": "Resolve all findings, verify the changes and account for false positives in the result.",
            "tasks": [{"key": "fix", "title": title, "body": body, "model_tag": "medium"}]}
    path = flow.temp_text(json.dumps(plan))
    try:
        made = flow.plan(path, slot_tag=TAG)
    finally:
        path.unlink(missing_ok=True)
    work = str(made["tasks"]["fix"]["work"])
    flow.tasks("edit", work, "--type", FIX)
    flow.tasks("field", work, "matt_flow_role", "work")
    flow.tasks("field", work, "matt_flow_verify_head", "true")
    flow.tasks("field", str(made["tasks"]["fix"]["tests"]), "matt_flow_arc_priority", "true")
    flow.tasks("field", work, "scan", str(tid))
    flow.set_field_file(task, "plan", made)


def publish(task):
    """Start work on precisely the tree the validators read, even if dev advanced during the scan."""
    fields = task["fields"]
    made, commit = fields["plan"], fields["commit"]
    land, chain = str(made["land"]), made["chain"]
    if flow.tasks("show", land)["status"] != "draft":
        return
    main = flow.root()
    ref = f"refs/heads/{chain}"
    remote = flow.has_origin(main)
    at, error = flow.remote_ref(chain, main) if remote else flow.local_ref(ref, main)
    if error or (at and at != commit):
        raise flow.FlowError(error or f"{chain} moved away from the checked commit {commit}")
    if not at:
        if remote:
            flow.git("push", "-q", f"--force-with-lease={ref}:", "origin", f"{commit}:{ref}",
                     cwd=main, env={pr.PUSH_ENV: "1"})
        else:
            flow.git("branch", chain, commit, cwd=main)
    flow.tasks("release", land)


def stale(cwd, selection, head):
    """Compare selected paths between the two committed trees, including mode and name changes."""
    expected = selection.get("expected_commit")
    if expected is None or expected == head:
        return False
    diff = subprocess.run(["git", "diff-tree", "-r", "--no-commit-id", "--name-only", "--no-renames",
                           "-z", expected, head, "--"], cwd=cwd, capture_output=True)
    if diff.returncode:
        raise flow.FlowError(diff.stderr.decode("utf-8", "replace"))
    changed = set(diff.stdout.split(b"\0"))
    paths = {entry["path"] for entry in selection["entries"]}
    if any(path.encode("utf-8") in changed for path in paths):
        return True
    # A caller can use a filesystem alias, for example different casing on Windows.
    if any(path.encode("utf-8") in changed for path in gates.canonical(cwd, paths).values()):
        return True
    # Deleted names cannot be resolved through the new checkout. With renames
    # disabled the diff also holds their exact spelling from the expected tree.
    if flow.git("config", "--bool", "core.ignorecase", cwd=cwd, check=False) == "true":
        folded = {p.decode("utf-8", "surrogateescape").casefold() for p in changed}
        return any(path.casefold() in folded for path in paths)
    return False


def scan(api, tid):
    task = flow.tasks("show", str(tid))
    fields = task["fields"]
    if not fields.get("plan"):
        cwd = Path(fields["slot"])
        head = flow.git("rev-parse", "HEAD", cwd=cwd)
        try:
            if flow.branch_of(cwd) != scan_branch(task):
                raise flow.FlowError("the assigned slot no longer holds the scan branch")
            dev = flow.chain_base(cwd, flow.dev_branch())
            if head != flow.git("rev-parse", dev, cwd=cwd):
                flow.tasks("move", str(tid), "open", "--reason", "dev moved before validation")
                return
            if stale(cwd, fields["selection"], head):
                # Replace any earlier attempt so a retry cannot expose its partial evidence.
                flow.set_field_file(task, "scan", {"stale": True, "commit": head})
            else:
                doc = checks.run(api, cwd, fields["selection"])
                doc["validator_set"] = api.set.hash
                previous = fields.get("scan")
                if previous and not previous.get("stale") and previous.get("commit", fields.get("commit")) == head:
                    checks.retain(doc, previous)
                doc["commit"] = head
                flow.set_field_file(task, "scan", doc)
                flow.set_field(task, "commit", head)
                if doc["exit"] == gates.INCOMPLETE:
                    raise flow.FlowError("Incomplete validation: " + checks.reason(doc))
                if doc["violations"]:
                    make_plan(task, doc, head)
        finally:
            release(cwd, f"upkeep{tid}", scan_branch(task), head)
    else:
        # A session interrupted between persisting the plan and returning the scan slot.
        release(fields["slot"], f"upkeep{tid}", scan_branch(task), fields["commit"])
    if fields.get("plan"):
        publish(task)
        message = f"Findings at {fields['commit']}, see {fields['plan']['chain']} (land #{fields['plan']['land']})"
    elif fields["scan"].get("stale"):
        message = f"Stale selection at {head}. Selected files changed, nothing checked."
    else:
        rows = checks.outcomes(fields["selection"], fields["scan"], None, [])
        skipped = sum(row["outcome"] == "not checked" for row in rows)
        message = (f"{skipped} file/validator pairs not checked at {fields['commit']}" if skipped
                   else f"Clean at {fields['commit']}")
    flow.tasks("section", str(tid), "result", message)
    flow.tasks("move", str(tid), "done")


def verify(api, work, source):
    """Tie a successful rerun to the committed work and the exact explanations the owner will see."""
    cwd = Path(work["fields"]["slot"])
    tid = str(work["id"])
    commit = flow.git("rev-parse", "HEAD", cwd=cwd)
    if flow.branch_of(cwd) != f"task/{tid}" or flow.dirty(cwd):
        raise flow.FlowError("Commit your work in the assigned slot before checking it")
    if "verified" in work["fields"]:
        flow.tasks("field", tid, "verified", "--remove")
    initial = source["scan"]["violations"]
    findings = initial + work["fields"].get("additional", [])
    reasons = checks.exceptions(work, findings)
    tree = flow.git("rev-parse", "HEAD^{tree}", cwd=cwd)
    original = flow.git("rev-parse", source["commit"] + "^{tree}", cwd=cwd)
    # Stable finding numbers also index the trees on which a validator reported them.
    seen = work["fields"].get("finding_trees", {})
    for n in range(1, len(findings) + 1):
        seen.setdefault(str(n), [original if n <= len(initial) else tree])
    selection = source["selection"]
    aliases = source["scan"].get("aliases") or {}
    selection = checks.recheck_selection(selection, aliases, findings, findings[len(initial):], cwd)
    doc = checks.run(api, cwd, selection, source["commit"], aliases or None)
    numbers = {checks.identity(v): n for n, v in enumerate(findings, 1)}
    for v in doc["violations"]:
        key = checks.identity(v)
        number = numbers.get(key)
        if number is None or (number in reasons and not checks.same_subject(
                cwd, findings[number - 1], v, seen[str(number)][0], tree)):
            findings.append(v)
            numbers[key] = len(findings)
        trees = seen.setdefault(str(numbers[key]), [])
        if tree not in trees:
            trees.append(tree)
    if len(findings) > len(initial) + len(work["fields"].get("additional", [])):
        flow.set_field_file(work, "additional", findings[len(initial):])
    flow.set_field_file(work, "finding_trees", seen)
    if doc["exit"] == gates.INCOMPLETE:
        flow.set_field_file(work, "unchecked", doc["unchecked"])
        why = "Incomplete validation: " + checks.reason(doc)
        flow.tasks("move", tid, "blocked", "--reason", why[:1500])
        return why
    left, missed, fixed, false = [], [], [], []
    for n, v in enumerate(findings, 1):
        if n in reasons:
            false.append({**v, "number": n, "reason": reasons[n]})
            continue
        validator = v["validator"]
        uncovered = [p for p in checks.inputs(v) if (cwd / p).is_file()
                     and p not in doc["coverage"].get(validator, [])]
        if uncovered:
            missed.extend({"path": p, "validator": validator, "why": f"finding {n} was not rechecked"}
                          for p in uncovered)
        elif tree in seen[str(n)]:
            left.append(f"{n}. {json.dumps(v, ensure_ascii=False)}")
        else:
            fixed.append({**v, "number": n})
    if missed:
        flow.set_field_file(work, "unchecked", missed)
        return "Restore validator coverage or explain the false findings:\n" + checks.reason({"unchecked": missed})
    if "unchecked" in work["fields"]:
        flow.tasks("field", tid, "unchecked", "--remove")
    if left:
        return f"Fix the remaining findings ({', '.join(doc['reports'])}):\n" + "\n".join(left)
    if commit != flow.git("rev-parse", "HEAD", cwd=cwd) or flow.dirty(cwd):
        return "The work changed during validation. Commit and check it again."
    unchanged = tree == original
    flow.set_field_file(work, "verified", {"commit": commit, "false": false, "report": doc["report"],
                                           "fixed": fixed,
                                           "unchanged": unchanged, "reports": doc["reports"],
                                           "result": flow.section(work, "result")})
    return ""


def finish(api, data):
    work = flow.tasks("show", str(data["task"]["id"]))
    if not flow.handed(work):
        return
    fields = work["fields"]
    source = flow.tasks("show", str(fields["scan"]))["fields"]
    if fields.get("retiring"):
        return retire(work, source)
    cwd = Path(fields["slot"])
    if flow.branch_of(cwd) != f"task/{work['id']}":
        raise flow.FlowError("the assigned slot no longer holds the work branch")
    if not flow.uncommitted(work, cwd):
        return
    # Owner recording may commit catalog and perma changes. Verify the actual review head.
    if flow.git("rev-parse", "HEAD^{tree}", cwd=cwd) != flow.git(
            "rev-parse", source["commit"] + "^{tree}", cwd=cwd):
        flow.finish_work(data)
    proof = fields.get("verified", {})
    if (proof.get("commit") != flow.git("rev-parse", "HEAD", cwd=cwd)
            or proof.get("result") != flow.section(work, "result")):
        why = verify(api, work, source)
        if why:
            if flow.tasks("show", str(work["id"]))["status"] != "blocked":
                flow.send_back(work["id"], "validators", why[:3000])
            return
    flow.settled(work, "validators")
    if not fields["verified"]["unchanged"]:
        return
    flow.set_field(work, "retiring", True)
    retire(work, source)


def retire(work, source):
    """All findings explained. On a repeated finish the slot may already hold someone else's work."""
    fields = work["fields"]
    plan = source["plan"]
    for tid in (plan["land"], plan["post_merge"], plan["merge"], plan["end"], fields["tests"], fields["check"]):
        tail = flow.tasks("show", str(tid))
        if tail["status"] == "open" and tail["fields"].get("plan_token") == source["token"]:
            flow.tasks("move", str(tid), "dropped", "--reason", "all findings were false positives")
    release(fields["slot"], f"t{work['id']}", f"task/{work['id']}", fields["verified"]["commit"])
    trouble, _ = flow.cleanup_branch(work, plan["chain"], source["commit"], flow.root())
    if trouble:
        raise flow.FlowError("\n".join(trouble))
