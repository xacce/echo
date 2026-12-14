"""The snapshot's contract and its reader (exported).

A snapshot is one JSON document of what this machine offers and how loaded it is, taken by the machine's collector
(`resources serve`, a runner starts it):

    {
      "snapshot": 1,                  the shape of this document; grows by adding keys, never changes one
      "seq": 12,                      this collector run's sample number, from 1
      "at": "2026-12-14T14:04:41.835+00:00",   the wall clock when the sample was taken
      "interval": 1.002,              seconds since the previous sample of this run; null for the first
      "collector": {                  who serves this document
        "pid": 1234, "birth": "1337...",   the process, and its birth token: a reused pid is another process
        "epoch": "9f3a...",           this collector run, a new one every election; every history sample names it
        "unit_api": 1                 the api version of the `resources` artifact that serves (unit.json `api`)
      },
      "values": {name: record},       measurements over time: rates and totals
      "resources": {name: record},    what the machine has, the input a scheduler decides with
      "stats": {"written": 3, "buffered": 1, "lost": 0},   this epoch's history: samples written, waiting to be
                                      written (this one included), lost from the buffer or by a failed write
      "problems": ["..."]             what the collector could not do, in a line each
    }

Every record of `values` and `resources` has one shape:

    "cpu.used": {"value": 0.42, "unit": "fraction", "interval": 1.002, "source": "GetSystemTimes", "quality": "ok"}

`value` is a finite number or null; null is a gap with its `reason`, never a zero. `interval` is the seconds the value
covers when it is a rate (null or not below zero), and null for a total since boot (a counter: two snapshots subtracted
give the load of any interval), for what the machine has (`resources`), or for a value that is not measured. `source`
names where the number came from (`unit` and `source` are strings). `quality` says how far it can be trusted, and
whether the record carries a number:

    ok        measured this sample: a value
    partial   measured, but a part of it is not (a device that did not answer): a value
    stale     the source did not answer this sample: the last value it measured, a `reason` says why
    pending   no baseline yet: the rate of a counter comes with the next measuring sample; no value, a `reason`
    missing   the source is unavailable or not permitted, or gave no usable record; no value, a `reason`

A record that breaks any of that never reaches a reader: it becomes a `missing` record with its `reason` and a line
in the snapshot's `problems`.

A source that cannot be read leaves the other measurements of the same snapshot in place.

The document grows by addition: `snapshot` 1 names this shape, and a new measurement is a new key of
`values`/`resources`, never a changed meaning of an old one; a reader ignores the keys it does not know and refuses a
document of a snapshot version it does not read.

The collector keeps what it serves in the machine's scratch history store (`ECHO_HOME/state/resources/history/`,
`samples.jsonl`, rotated to one previous file): a `{"event": "start", "epoch": ...}` record opens each collector epoch,
then its samples as they were served, and a `{"event": "end", "epoch": ..., "samples": N, "stats": ...}` record
closes it when the collector stops cleanly. What the history shows of an epoch: a start with no end was cut off (the
runner was killed, the machine went down); a `seq` missing between two of its samples was dropped from the buffer or
failed to be written, and `stats.lost` of its later samples counts those; a clean `end` carries the epoch's totals.

    from echo_ext.resources.api import snapshot
    document = snapshot(api)

`api` may be any unit's api that requires `resources` (or resources' own): the reader reaches resources' stores
itself. A snapshot is the collector's last sample, and `at` says when it was taken: at most `poll_seconds` old while
someone keeps reading; after an idle stretch the first read still gets the last sample (at most `idle_seconds` old)
and wakes the collector, so the next one is fresh within `poll_seconds`; reading never waits for the next poll or for
the history write. The collector is a service of the machine, not of a project: one per machine serves every project,
runner and slot, and its `protocol` and `snapshot` versions must be the ones this echo reads — a mismatch says so with
both numbers.
"""
import math

from . import transport

SNAPSHOT = 1
QUALITIES = ("ok", "partial", "pending", "stale", "missing")
MEASURED = ("ok", "partial", "stale")  # a record that carries a number
GAPS = ("pending", "missing")  # a record that carries a reason instead


def _number(value):
    """A finite float, or None for anything else (`True` is not a number here)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _gap(unit: str, source: str, reason: str) -> dict:
    return {"value": None, "unit": unit, "interval": None, "source": source, "quality": "missing",
            "reason": reason}


def _record(value, unit, interval, source, quality, reason) -> tuple[dict, str | None]:
    """(record, problem): the one place the record contract is enforced.

    `unit` and `source` are strings; `interval` is null or seconds not below zero; `quality` is of QUALITIES; and the
    quality agrees with the value: a measured one (`ok`, `partial`, `stale`) carries a finite number, a gap
    (`pending`, `missing`) carries null and a `reason`. A record that breaks any of that comes back as a `missing`
    record whose reason is the problem."""
    if not isinstance(unit, str):
        return _gap("", "", "the unit is not a string"), "the unit is not a string"
    if not isinstance(source, str):
        return _gap(unit, "", "the source is not a string"), "the source is not a string"
    if quality not in QUALITIES:
        return _gap(unit, source, f"unknown quality {quality!r}"), f"unknown quality {quality!r}"
    if interval is not None:
        seconds = _number(interval)
        if seconds is None or seconds < 0:
            return _gap(unit, source, "the interval is not seconds"), "bad interval"
        interval = seconds
    reason = reason if isinstance(reason, str) and reason else None
    if quality in GAPS:
        if value is not None:
            return _gap(unit, source, f"a {quality} record carried a value"), "a gap with a value"
        if reason is None:
            return _gap(unit, source, f"a {quality} record without a reason"), "a gap without a reason"
        return {"value": None, "unit": unit, "interval": interval, "source": source, "quality": quality,
                "reason": reason}, None
    if value is None:
        why = reason or "a measured quality without a value"
        return _gap(unit, source, why), "a measured quality without a value"
    amount = _number(value)
    if amount is None:
        return _gap(unit, source, f"not a finite number ({value!r})"), "not a finite number"
    record = {"value": amount, "unit": unit, "interval": interval, "source": source, "quality": quality}
    if reason:
        record["reason"] = reason
    return record, None


def measured(value, unit: str, *, interval=None, source: str = "", quality: str = "ok", reason=None) -> dict:
    """One record: its value with the unit it is in, the interval it covers, its source and its quality.

    The record contract is enforced here as it is at the document boundary: a record that breaks it comes back as a
    `missing` one whose reason says what was wrong."""
    record, _problem = _record(value, unit, interval, source, quality, reason)
    return record


def missing(unit: str, *, source: str = "", reason: str) -> dict:
    """A measurement that could not be taken: null with its reason, never a zero."""
    return measured(None, unit, source=source, quality="missing", reason=reason)


def pending(unit: str, *, source: str = "", reason: str) -> dict:
    """A measurement whose source exists but has no baseline yet."""
    return measured(None, unit, source=source, quality="pending", reason=reason)


def stale(value, unit: str, *, source: str = "", reason: str) -> dict:
    """The last value a source measured before it stopped answering."""
    return measured(value, unit, source=source, quality="stale", reason=reason)


def checked(record) -> tuple[dict, str | None]:
    """(the record as the contract promises it, the problem when the given one was not one)."""
    if not isinstance(record, dict):
        return missing("", reason="not a measurement record"), "not a measurement record"
    return _record(record.get("value"), record.get("unit"), record.get("interval"), record.get("source"),
                   record.get("quality"), record.get("reason"))


def document(seq: int, at: str, interval, collector: dict, values, resources, stats: dict, problems) -> dict:
    """The snapshot as its readers get it: `snapshot` for the shape, the sample's number and time, the collector that
    serves it, the records, what the history kept, and what the collector could not do.

    A record that is not one never reaches a reader as such: it becomes a missing record and a problem; the document's
    own `interval` is seconds or null too."""
    found = [str(problem) for problem in (problems or [])]
    if interval is not None:
        seconds = _number(interval)
        if seconds is None or seconds < 0:
            found.append("interval: not seconds")
            interval = None
        else:
            interval = seconds
    clean = {}
    for section, given in (("values", values), ("resources", resources)):
        records = {}
        if not isinstance(given, dict):
            found.append(f"{section}: not a table of records")
            given = {}
        for name, record in given.items():
            fixed, problem = checked(record)
            if problem:
                found.append(f"{name}: {problem}")
            records[str(name)] = fixed
        clean[section] = records
    return {"snapshot": SNAPSHOT, "seq": seq, "at": at, "interval": interval, "collector": collector,
            "values": clean["values"], "resources": clean["resources"], "stats": stats, "problems": found}


def snapshot(api, timeout: float | None = None) -> dict:
    """The machine's current snapshot; `api.EchoError` with the reason when no collector serves the machine.

    `api` is any api that requires resources (or resources' own): the stores reached are resources'."""
    api = api.of("resources")
    try:
        document_ = transport.read(api.store("runtime"), transport.TIMEOUT if timeout is None else timeout)
    except transport.Unavailable as exc:
        raise api.EchoError(f"resources: {exc}") from None
    version = document_.get("snapshot")
    if version != SNAPSHOT:
        raise api.EchoError(f"resources: the machine's collector serves snapshot {version}, this echo reads "
                            f"{SNAPSHOT}: stop the machine's runners and start them again")
    return document_
