import pytest

from labfactory import source_drafter, workers
from labfactory.context import ContextError


def _seen_at(store, name="Bench worker"):
    return store.connection.execute("SELECT seen_at FROM worker_heartbeats WHERE worker=?", (name,)).fetchone()[0]


def test_seen_then_active(store):
    assert workers.active(store) == [] and not workers.any_active(store)
    workers.seen(store, "Bench worker")
    rows = workers.active(store)
    assert len(rows) == 1 and rows[0]["worker"] == "Bench worker" and 0 <= rows[0]["age_seconds"] < 5
    assert workers.any_active(store)


def test_seen_writes_at_most_once_a_minute(store):
    workers.seen(store, "Bench worker")
    store.connection.execute("UPDATE worker_heartbeats SET seen_at = unixepoch() - 10")
    before = _seen_at(store)
    workers.seen(store, "Bench worker")
    assert _seen_at(store) == before
    store.connection.execute("UPDATE worker_heartbeats SET seen_at = unixepoch() - 61")
    before = _seen_at(store)
    workers.seen(store, "Bench worker")
    assert _seen_at(store) > before


def test_stale_workers_are_not_active(store):
    workers.seen(store, "Bench worker")
    store.connection.execute("UPDATE worker_heartbeats SET seen_at = unixepoch() - 301")
    assert workers.active(store) == [] and not workers.any_active(store)


def test_seen_rejects_bad_names_before_writing(store):
    for name in ("", None, "x" * 161, 5):
        with pytest.raises(ContextError):
            workers.seen(store, name)
    workers.seen(store, "x" * 160)


def test_drafter_is_available_only_with_a_connected_worker(store):
    assert not source_drafter.available(store)
    workers.seen(store, "Bench worker")
    assert source_drafter.available(store)
