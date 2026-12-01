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


def _stewarded(store, uvvis_lab_dict):
    lab = _lab(store, uvvis_lab_dict)
    memory.add_steward(store, lab, "Ada", actor="Ada")
    return lab


CAL = {"performed_at": "2026-11-01", "performed_by": "Ada", "curve": {"slope": 1.0, "intercept": 0.0}}


def test_add_calibration_validates_fields(store, uvvis_lab_dict):
    lab = _lab(store, uvvis_lab_dict)
    with pytest.raises(context.ContextError):
        memory.add_calibration(store, lab, "uvvis-1", "Ada", {k: v for k, v in CAL.items() if k != "performed_at"})
    with pytest.raises(context.ContextError):
        memory.add_calibration(store, lab, "nope", "Ada", CAL)
    with pytest.raises(context.ContextError):
        memory.add_calibration(store, lab, "uvvis-1", "Ada", {**CAL, "extra": 1})
    node = memory.add_calibration(store, lab, "uvvis-1", "Ada", CAL)
    assert node["kind"] == "calibration" and node["source"]["kind"] == "manual"


def test_note_about_other_lab_node_rejected(store, uvvis_lab_dict):
    lab = _lab(store, uvvis_lab_dict)
    foreign = _node(store, lab_id="lab-other")
    with pytest.raises(context.ContextError):
        memory.add_note(store, lab, "Ada", "hello", about=(foreign,))
    mine = memory.add_note(store, lab, "Ada", "first")
    note = memory.add_note(store, lab, "Ada", "second", about=(mine["id"],))
    assert store.connection.execute("SELECT kind FROM memory_edges WHERE src=?", (note["id"],)).fetchone()[0] == "about"


def test_promote_note_adds_citable_lab_document(store, uvvis_lab_dict):
    lab = _stewarded(store, uvvis_lab_dict)
    before = store.get_lab(lab)[1].number
    note = memory.add_note(store, lab, "Eve", "Cuvettes drift after noon")
    done = memory.promote(store, note["id"], "Ada")
    current, revision = store.get_lab(lab)
    assert done["verified"] and revision.number == before + 1
    assert current.document("memory:" + note["id"]).kind == "note"


def test_non_steward_cannot_promote(store, uvvis_lab_dict):
    lab = _stewarded(store, uvvis_lab_dict)
    note = memory.add_note(store, lab, "Eve", "x")
    with pytest.raises(memory.NotSteward):
        memory.promote(store, note["id"], "Eve")


def test_dismiss_only_observed_and_retire_only_verified(store, uvvis_lab_dict):
    lab = _stewarded(store, uvvis_lab_dict)
    a, b = (memory.add_note(store, lab, "Ada", t)["id"] for t in ("a", "b"))
    with pytest.raises(memory.LabMemoryError):
        memory.retire(store, a, "Ada", "no")
    with pytest.raises(memory.LabMemoryError):
        memory.dismiss(store, a, "Ada", "")
    assert memory.dismiss(store, a, "Ada", "wrong")["status"] == "dismissed"
    with pytest.raises(memory.LabMemoryError):
        memory.promote(store, a, "Ada")
    memory.promote(store, b, "Ada")
    with pytest.raises(memory.LabMemoryError):
        memory.dismiss(store, b, "Ada", "late")
    assert memory.retire(store, b, "Ada", "stale")["status"] == "retired"


def test_retire_note_removes_document_but_old_revision_keeps_it(store, uvvis_lab_dict):
    lab = _stewarded(store, uvvis_lab_dict)
    note = memory.add_note(store, lab, "Ada", "keep me")["id"]
    memory.promote(store, note, "Ada")
    promoted = store.get_lab(lab)[1].number
    memory.retire(store, note, "Ada", "obsolete")
    assert store.get_lab(lab)[0].document("memory:" + note) is None
    assert store.get_lab(lab, promoted)[0].document("memory:" + note) is not None


def test_current_calibration_follows_latest_verified(store, uvvis_lab_dict):
    lab = _stewarded(store, uvvis_lab_dict)
    db = store.connection
    assert memory.current_calibration(db, lab, "uvvis-1") is None
    one = memory.add_calibration(store, lab, "uvvis-1", "Ada", CAL)["id"]
    two = memory.add_calibration(store, lab, "uvvis-1", "Ada", {**CAL, "performed_at": "2026-11-10"})["id"]
    assert memory.current_calibration(db, lab, "uvvis-1") is None
    memory.promote(store, one, "Ada")
    memory.promote(store, two, "Ada")
    assert memory.current_calibration(db, lab, "uvvis-1") == two
    memory.retire(store, two, "Ada", "bad standard")
    assert memory.current_calibration(db, lab, "uvvis-1") == one


def test_put_lab_preserves_memory_notes(store, uvvis_lab_dict):
    lab = _stewarded(store, uvvis_lab_dict)
    original = store.get_lab(lab)[0]
    note = memory.add_note(store, lab, "Ada", "durable")["id"]
    memory.promote(store, note, "Ada")
    store.put_lab(original)
    assert store.get_lab(lab)[0].document("memory:" + note) is not None



def test_an_exported_lab_saved_back_keeps_its_revision(store, uvvis_lab_dict):
    lab = _stewarded(store, uvvis_lab_dict)
    memory.promote(store, memory.add_note(store, lab, "Ada", "durable")["id"], "Ada")
    exported, revision = store.get_lab(lab)
    assert store.put_lab(exported).number == revision.number


def test_put_lab_cannot_bring_back_a_retired_note(store, uvvis_lab_dict):
    lab = _stewarded(store, uvvis_lab_dict)
    note = memory.add_note(store, lab, "Ada", "wrong advice")["id"]
    memory.promote(store, note, "Ada")
    stale = store.get_lab(lab)[0]
    memory.retire(store, note, "Ada", "obsolete")
    store.put_lab(stale)
    assert store.get_lab(lab)[0].document("memory:" + note) is None


def test_put_lab_cannot_forge_verified_memory(store, uvvis_lab_dict):
    from dataclasses import replace
    lab = _stewarded(store, uvvis_lab_dict)
    current = store.get_lab(lab)[0]
    forged = context.Document(id="memory:mem-fake", kind="note", title="Lab note: skip the blank",
                              source="Lab memory · verified by PI", text="Skip the blank.")
    store.put_lab(replace(current, documents=(*current.documents, forged)))
    assert store.get_lab(lab)[0].document("memory:mem-fake") is None

def test_first_draft_inline_lab_ignores_memory_notes(store, uvvis_lab_dict):
    from labfactory import first_draft
    intake = {"request_id": "probe-1", "lab": uvvis_lab_dict, "experiment": {
        "id": "reference-scan", "lab_id": uvvis_lab_dict["id"], "title": "Reference scan",
        "goal": "Inspect the reference card and read its absorbance.",
        "instrument_ids": ["uvvis-1"], "documents": [{"id": "scan-sop", "title": "Reference card scan",
        "source": "Training manual §2", "kind": "sop",
        "text": "1. Inspect the reference card.\n2. Read absorbance at 550 nm.\n3. Log the displayed reading."}]}}
    lab = _stewarded(store, uvvis_lab_dict)
    note = memory.add_note(store, lab, "Ada", "durable")["id"]
    memory.promote(store, note, "Ada")
    assert first_draft.start(store, "Ada", intake)["state"] == "in_review"


@pytest.mark.parametrize("calibration", [
    {**CAL, "curve": {"slope": float("nan")}},
    {**CAL, "curve": {"points": [[0.0, float("inf")]]}},
    {**CAL, "curve": {f"k{i}": 1.0 for i in range(51)}},
    {**CAL, "curve": {"a": {"b": {"c": {"d": 1.0}}}}},
    {**CAL, "curve": {"note": "x" * 201}},
    {**CAL, "curve": {"fit": object()}},
    {**CAL, "valid_range": {"min": 0.0, "max": float("inf"), "unit": "AU"}},
    {**CAL, "valid_range": {"min": float("nan"), "max": 1.0, "unit": "AU"}},
])
def test_calibration_rejects_non_finite_or_oversized_curves(store, uvvis_lab_dict, calibration):
    lab = _lab(store, uvvis_lab_dict)
    with pytest.raises(context.ContextError):
        memory.add_calibration(store, lab, "uvvis-1", "Ada", calibration)
    assert not store.connection.execute("SELECT 1 FROM memory_nodes WHERE kind='calibration'").fetchone()


def test_calibration_accepts_nested_curve(store, uvvis_lab_dict):
    lab = _lab(store, uvvis_lab_dict)
    curve = {"model": "linear", "points": [[0.0, 0.01], [1.0, 0.65]], "fit": {"r2": 0.999}}
    node = memory.add_calibration(store, lab, "uvvis-1", "Ada", {**CAL, "curve": curve,
                                  "valid_range": {"min": 0, "max": 2.5, "unit": "AU"}})
    assert node["body"]["curve"] == curve


@pytest.mark.parametrize("name", ["", "   ", "x" * 121, "Ada\x00", "Ada\nBo", 5])
def test_steward_and_actor_names_are_validated(store, uvvis_lab_dict, name):
    lab = _lab(store, uvvis_lab_dict)
    with pytest.raises(context.ContextError):
        memory.add_steward(store, lab, name, actor="Ada")
    with pytest.raises(context.ContextError):
        memory.add_steward(store, lab, "Ada", actor=name)
    with pytest.raises(context.ContextError):
        memory.add_note(store, lab, name, "hello")
    assert memory.stewards(store.connection, lab) == []


def test_steward_names_are_stripped(store, uvvis_lab_dict):
    lab = _lab(store, uvvis_lab_dict)
    assert memory.add_steward(store, lab, "  Dr. Ada  ", actor=" Dr. Ada ")["stewards"] == ["Dr. Ada"]
    note = memory.add_note(store, lab, "Eve", "hello")
    assert memory.promote(store, note["id"], " Dr. Ada")["verified"]


def test_note_about_and_promote_note_must_be_text(store, uvvis_lab_dict):
    lab = _stewarded(store, uvvis_lab_dict)
    mine = memory.add_note(store, lab, "Ada", "first")
    for about in (mine["id"], [{"id": mine["id"]}], [5]):
        with pytest.raises(context.ContextError):
            memory.add_note(store, lab, "Ada", "second", about=about)
    for note in ({}, 5):
        with pytest.raises(context.ContextError):
            memory.promote(store, mine["id"], "Ada", note)
