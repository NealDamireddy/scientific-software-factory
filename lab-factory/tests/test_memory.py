import sqlite3

import pytest

from labfactory import context, memory
from labfactory.store import NotFound, Store


def _lab(store, uvvis_lab_dict):
    lab = context.lab_from_dict(uvvis_lab_dict)
    store.put_lab(lab)
    return lab.id


def _node(store, lab_id="lab-a", ref="r1"):
    with store.transaction() as db:
        return memory.add_node(db, lab_id=lab_id, kind="note", body={"text": "x"}, actor="Ada",
                               source_kind="test", source_ref=ref)


def test_add_node_is_idempotent(store):
    assert _node(store) == _node(store)
    assert store.connection.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()[0] == 1


def test_new_node_is_observed_and_labeled(store):
    node = memory.get_node(store.connection, _node(store))
    assert node["status"] == "observed" and node["verified"] is False
    assert node["label"] == "Not verified by a lab steward"


def test_get_node_unknown(store):
    with pytest.raises(NotFound):
        memory.get_node(store.connection, "mem-missing")


def test_link_rejects_unknown_kind(store):
    a, b = _node(store, ref="a"), _node(store, ref="b")
    with pytest.raises(sqlite3.IntegrityError):
        memory.link(store.connection, a, b, "bogus")


def test_first_steward_bootstraps_then_only_stewards_add(store, uvvis_lab_dict):
    lab = _lab(store, uvvis_lab_dict)
    assert memory.add_steward(store, lab, "Ada", actor="Ada")["stewards"] == ["Ada"]
    with pytest.raises(memory.NotSteward):
        memory.add_steward(store, lab, "Bo", actor="Eve")
    assert memory.add_steward(store, lab, "Bo", actor="Ada")["stewards"] == ["Ada", "Bo"]
    memory.require_steward(store.connection, lab, "Bo")
    with pytest.raises(memory.NotSteward):
        memory.require_steward(store.connection, lab, "Eve")


def test_add_steward_requires_registered_lab(store):
    with pytest.raises(NotFound):
        memory.add_steward(store, "missing-lab", "Ada", actor="Ada")


def test_shared_labs(store, uvvis_lab_dict):
    lab = _lab(store, uvvis_lab_dict)
    assert memory.is_shared_lab(store, "research-workspace")
    assert memory.is_shared_lab(store, "tabular-workspace")
    assert memory.is_shared_lab(store, "reference-lab-" + "a" * 64)
    assert not memory.is_shared_lab(store, lab)


def test_existing_database_gains_memory_tables(tmp_path):
    path = tmp_path / "old.db"
    store = Store(path)
    names = [r[0] for r in store.connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'memory_%'")]
    for name in names:
        store.connection.execute(f"DROP TABLE {name}")
    store.close()
    with Store(path) as reopened:
        assert reopened.connection.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()[0] == 0
