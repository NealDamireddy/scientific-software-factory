"""Record which background workers have checked in recently."""

from .context import ContextError

HEARTBEAT_EVERY = 60
FRESH = 300


def seen(store, worker) -> None:
    if not isinstance(worker, str) or not 0 < len(worker) <= 160:
        raise ContextError("Name the worker with 1 to 160 characters.")
    store.connection.execute(
        """INSERT INTO worker_heartbeats (worker, seen_at) VALUES (?, unixepoch())
           ON CONFLICT(worker) DO UPDATE SET seen_at = unixepoch()
           WHERE unixepoch() - seen_at >= ?""", (worker, HEARTBEAT_EVERY))


def active(store) -> list[dict]:
    rows = store.connection.execute(
        """SELECT worker, seen_at, unixepoch() - seen_at AS age_seconds FROM worker_heartbeats
           WHERE unixepoch() - seen_at <= ? ORDER BY seen_at DESC, worker""", (FRESH,)).fetchall()
    return [{"worker": r[0], "seen_at": r[1], "age_seconds": r[2]} for r in rows]


def any_active(store) -> bool:
    return bool(active(store))
