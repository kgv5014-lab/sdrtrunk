"""Cooperative admission for background model jobs. Live requests never enter this gate."""
from contextlib import contextmanager


@contextmanager
def background_slot(workload, kind: str):
    """Try once without blocking a live worker or shutdown. The caller owns its retry policy."""
    if workload is None or not workload.enabled:
        yield True
    elif workload.defer(kind) or not workload.background_lock.acquire(blocking=False):
        yield False
    else:
        try:
            yield True
        finally:
            workload.background_lock.release()
