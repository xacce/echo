"""The reports this unit gives `versions:report` itself: the tasks' cards (tasks knows nothing of versions)."""
from echo_ext.tasks import status
from echo_ext.tasks.store import Store


def tasks(api, payload) -> list[dict]:
    """Every unit in work as one card, as `tasks status` gives it; read only, as the person sees it."""
    with Store(api, readonly=True, scoped=False) as store:
        return status.report(store) if store.exists else []
