class EchoError(Exception):
    """An expected failure: one line for a person, exit code 1, no traceback."""


class Busy(EchoError):
    """A lock asked with a bounded wait (`store.lock(wait=...)`) is still held by another process."""


class Refuse(Exception):
    """Raised by a veto handler: the action must not happen, for this reason."""


class Refused(EchoError):
    """A veto point refused: every (contribution id, reason)."""

    def __init__(self, point: str, reasons: list[tuple[str, str]]):
        self.point = point
        self.reasons = reasons
        super().__init__("\n".join(f"{cid}: {why}" for cid, why in reasons))
