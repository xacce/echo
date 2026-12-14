"""The snapshot's contract and its reader (exported).

A snapshot is one JSON document of what this machine offers and how loaded it is, taken by the machine's collector
(`resources serve`, a runner starts it). Every measurement is a record of one shape:

    "cpu.used": {"value": 0.42, "unit": "fraction", "interval": 1.002, "source": "GetSystemTimes", "quality": "ok"}

`value` is a number or null; null is a gap with its `reason`, never a zero. `interval` is the seconds the value covers
when it is a rate, and null for a total since boot (a counter: two snapshots subtracted give the load of any interval)
or for a value that is not measured. `source` names where the number came from. `quality` says how far it can be
trusted:

    ok        measured
    partial   measured, but a part of it is not (a device that did not answer)
    pending   no baseline yet: the rate of a counter comes with the next sample
    stale     the source has not answered since the `reason` says
    missing   the source is unavailable or not permitted; `reason` says why

A source that cannot be read leaves the other measurements of the same snapshot in place.

`resources` is what the machine has, the input a scheduler decides with: `cpu.logical` today, memory, disks, network
and GPU as their samplers arrive. The document grows by addition: `contract` 1 names this shape, and a new
measurement is a new key of `values`/`resources`, never a changed meaning of an old one; a reader ignores the keys it
does not know.

    from echo_ext.resources.api import snapshot
    document = snapshot(api)

A snapshot is the collector's last sample, so it is as old as the sample interval at most; reading never waits for the
next poll or for the history write. The collector is a service of the machine, not of the project: a project reads
what any project's runner started.
"""
from . import transport

CONTRACT = 1
QUALITIES = ("ok", "partial", "pending", "stale", "missing")


def measured(value, unit: str, *, interval=None, source: str = "", quality: str = "ok", reason=None) -> dict:
    """One measurement: its value with the unit it is in, the interval it covers, its source and its quality."""
    record = {"value": None if value is None else float(value), "unit": unit, "interval": interval,
              "source": source, "quality": quality}
    if reason:
        record["reason"] = reason
    return record


def missing(unit: str, *, source: str = "", reason: str) -> dict:
    """A measurement that could not be taken: null with its reason, never a zero."""
    return measured(None, unit, source=source, quality="missing", reason=reason)


def pending(unit: str, *, source: str = "", reason: str) -> dict:
    """A measurement whose source exists but has no baseline yet."""
    return measured(None, unit, source=source, quality="pending", reason=reason)


def document(seq: int, at: str, interval, collector: dict, values: dict, resources: dict, stats: dict,
             problems: list) -> dict:
    """The snapshot as its readers get it: `contract` for the shape, the sample's number and time, the collector that
    serves it, the measurements, what the machine offers, what the history kept, and what the collector could not do."""
    return {"contract": CONTRACT, "seq": seq, "at": at, "interval": interval, "collector": collector,
            "values": values, "resources": resources, "stats": stats, "problems": problems}


def snapshot(api, timeout: float | None = None) -> dict:
    """The machine's current snapshot; `api.EchoError` with the reason when no collector serves the machine."""
    store = api.store("runtime")
    try:
        return transport.read(store, transport.TIMEOUT if timeout is None else timeout)
    except transport.Unavailable as exc:
        raise api.EchoError(f"resources: {exc}") from None
