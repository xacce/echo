class EchoError(Exception):
    """An expected failure: one line for a person, exit code 1, no traceback."""


class Refuse(Exception):
    """Raised by a veto handler: the action must not happen, for this reason."""


class Refused(EchoError):
    """A veto point refused: every (contribution id, reason)."""

    def __init__(self, point: str, reasons: list[tuple[str, str]]):
        self.point = point
        self.reasons = reasons
        super().__init__("\n".join(f"{cid}: {why}" for cid, why in reasons))
