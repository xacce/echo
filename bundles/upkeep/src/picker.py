"""Budget by validator and line, including the context of a change."""
from collections import defaultdict
from itertools import groupby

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
        self.busy = {key for job in state["pending"] if job["validator"] == validator.name
                     for key in job["keys"]}
        self.files = {}
        self.changed = []
        self.backlog = []
        self.review = defaultdict(list)

    def add(self, path, content, ages):
        self.files[path] = content
        for n, (key, (date, fixes)) in enumerate(zip(content, ages), 1):
            versions = self.seen.get(key, {})
            if key in self.busy or self.validator.version in versions:
                continue
            if fixes >= 3:
                self.review[path].append(n)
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

        def recent(stop):
            for _, path, n in sorted(self.changed):
                if len(used) >= stop:
                    break
                if self.files[path][n - 1] in used:
                    continue
                include(path, n, "changed")
                for offset in (-1, 1, -2, 2):
                    if len(used) < stop and 1 <= n + offset <= len(self.files[path]):
                        include(path, n + offset, "context")

        reserve = max(1, limit // 5) if limit > 1 else int(turn % 5 == 4)
        recent(limit - reserve)
        # When even the backlog consists of changes, give the oldest ones a turn too.
        for date, path, n in sorted(self.backlog):
            if len(used) >= limit:
                break
            include(path, n, "older validator" if date else "unseen")
        for _, path, n in sorted(self.changed, key=lambda row: -row[0]):
            if len(used) >= limit:
                break
            include(path, n, "unseen")
        recent(limit)
        entries = [{"path": p, "ranges": ranges(lines)} for p, lines in selected.items()]
        return dict(validator=self.validator.name, version=self.validator.version, entries=entries,
                    keys=sorted(used), why=why)


def pick(validators, paths, read, state, limit):
    queues = [Queue(v, state) for v in validators]
    for path, oid in paths.items():
        applicable = [q for q in queues if q.validator.covers(path)]
        if applicable:
            content = list(keys(read(oid)))
            ages = expand(state["ages"].get(path), len(content))
            for q in applicable:
                q.add(path, content, ages)
    review = [dict(validator=q.validator.name, path=p, ranges=ranges(ns)) for q in queues for p, ns in q.review.items()]
    active = [q for q in queues if q.changed or q.backlog]
    picks = []
    if active:
        index = state["turn"] % len(active)
        active = active[index:] + active[:index]
        # Satisfy short queues first so a validator with few inputs wastes no budget.
        active = sorted(active[:limit], key=lambda q: len(q.changed) + len(q.backlog))
        for i, queue in enumerate(active):
            job = queue.take(limit // (len(active) - i), state["turn"])
            if job["entries"]:
                picks.append(job)
                limit -= len(job["keys"])
    return picks, review
