"""Budget by validator and line, including the context of a change."""
from collections import defaultdict

from .history import expand, keys


def ranges(numbers):
    result = []
    for n in sorted(numbers):
        if result and result[-1][1] == n - 1:
            result[-1][1] = n
        else:
            result.append([n, n])
    return result


class Queue:
    def __init__(self, validator, state):
        self.validator = validator
        self.seen = state["seen"].get(validator.name, {})
        self.excluded = state.get("excluded", {}).get(validator.name, {})
        self.busy = set()
        self.reserved = defaultdict(list)
        for job in state["pending"]:
            if job["validator"] == validator.name:
                self.busy.update(job["keys"])
                self.busy.update(job.get("scanned", []))
                for entry in job["entries"]:
                    self.reserved[entry["path"]].extend(entry["ranges"])
        self.files = {}
        self.changed = []
        self.backlog = []
        self.review = defaultdict(set)

    def add(self, path, oid, content, ages):
        self.files[path] = content
        excluded = self.excluded.get(path, {})
        if isinstance(excluded, dict) and excluded.get("scope") == [oid, self.validator.version]:
            for a, b in excluded["ranges"]:
                self.busy.update(content[a - 1:b])
        # A scan starts at the then-current dev. Hold both the requested location and
        # the original content, which may have moved elsewhere while the scan waits.
        for a, b in self.reserved.get(path, ()):
            self.busy.update(content[a - 1:b])
        for n, (key, (date, fixes)) in enumerate(zip(content, ages), 1):
            versions = self.seen.get(key, {})
            if key in self.busy or self.validator.version in versions:
                continue
            if fixes >= 3:
                self.review[path].add(n)
            elif versions:
                self.backlog.append((max(versions.values()), path, n))
            elif date:
                self.changed.append((-date, path, n))
            else:
                self.backlog.append((0, path, n))

    def take(self, limit, turn):
        selected = defaultdict(dict)
        used = set()
        why = []

        def include(path, n, reason):
            key = self.files[path][n - 1]
            if key in used or key in self.busy or n in self.review.get(path, ()):
                return
            used.add(key)
            selected[path][n] = key
            if why and why[-1]["path"] == path and why[-1]["reason"] == reason and why[-1]["last"] == n - 1:
                why[-1]["last"] = n
            else:
                why.append(dict(path=path, first=n, last=n, reason=reason))

        reserve = max(1, limit // 5) if limit > 1 else int(turn % 5 == 4)
        stop = limit - reserve
        self.changed.sort()
        for _, path, n in self.changed:
            if len(used) >= stop:
                break
            if self.files[path][n - 1] in used or self.files[path][n - 1] in self.busy:
                continue
            include(path, n, "changed")
            for offset in (-1, 1, -2, 2):
                if len(used) < stop and 1 <= n + offset <= len(self.files[path]):
                    include(path, n + offset, "context")
        self.backlog.sort()
        # Under a continuous stream of new code, periodically give the oldest
        # stale answer one reserved line, even with a one-line budget.
        if turn % 5 == 4:
            for date, path, n in self.backlog:
                if date and self.files[path][n - 1] not in used:
                    include(path, n, "older validator")
                    break
        for date, path, n in self.backlog:
            if date or len(used) >= limit:
                break
            include(path, n, "unseen")
        # When even the unseen backlog consists of changes, give the oldest ones a turn too.
        if len(used) < limit and self.changed:
            for _, path, n in sorted(self.changed, key=lambda row: -row[0]):
                if len(used) >= limit:
                    break
                include(path, n, "unseen")
        for date, path, n in self.backlog:
            if len(used) >= limit:
                break
            if date:
                include(path, n, "older validator")
        entries = [{"path": p, "ranges": ranges(lines)} for p, lines in selected.items()]
        return dict(validator=self.validator.name, version=self.validator.version, entries=entries,
                    keys=sorted(used), why=why)


def pick(validators, paths, read, state, limit):
    queues = [Queue(v, state) for v in validators]
    for path, oid in paths.items():
        applicable = [q for q in queues if q.validator.covers(path)]
        if applicable:
            content = list(keys(state, path, oid, read(oid)))
            ages = expand(state["ages"].get(path), len(content))
            for q in applicable:
                q.add(path, oid, content, ages)
    review = [dict(validator=q.validator.name, path=p, ranges=ranges(ns)) for q in queues for p, ns in q.review.items()]
    active = [q for q in queues if q.changed or q.backlog]
    picks = []
    if active:
        index = state["turn"] % len(active)
        active = active[index:] + active[:index]
        # Satisfy short queues first so a validator with few inputs wastes no budget.
        active = sorted(active[:limit], key=lambda q: len(q.changed) + len(q.backlog))
        turns = state.setdefault("turns", {})
        for i, queue in enumerate(active):
            name = queue.validator.name
            turn = turns.get(name, 0)
            job = queue.take(limit // (len(active) - i), turn)
            if job["entries"]:
                picks.append(job)
                turns[name] = turn + 1
                limit -= len(job["keys"])
    return picks, review
