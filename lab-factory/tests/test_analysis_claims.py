from uuid import uuid4

import pytest

from labfactory import analysis_requests as ar
from labfactory.context import experiment_from_dict, lab_from_dict
from labfactory.workorders import WorkOrderError

QUESTION = {"question": "Which alignment?", "summary": "Read the manual.", "html": ""}


@pytest.fixture
def key(store, uvvis_lab_dict, b12_experiment_dict):
    store.put_lab(lab_from_dict(uvvis_lab_dict))
    store.put_experiment(experiment_from_dict(b12_experiment_dict))
    data = {"request_id": str(uuid4()), "project": {"experiment_id": b12_experiment_dict["id"]},
            "objective": "Build an offline analysis app."}
    return ar.create(store, "reviewer", data, ar.APP_PREFIX)["id"]


def expire(store, key):
    with store.transaction() as db:
        db.execute("UPDATE analysis_claims SET expires=unixepoch()-1 WHERE request_id=?", (key,))


def lease(store, key):
    row = store.connection.execute("SELECT expires FROM analysis_claims WHERE request_id=?", (key,)).fetchone()
    return row and row["expires"]


def test_live_claim_blocks_another_worker(store, key):
    ar.claim(store, key, "A")
    assert lease(store, key) is not None
    with pytest.raises(WorkOrderError, match="no longer available"):
        ar.claim(store, key, "B")
    assert ar.detail(store, key)["worker"] == "A"


def test_expired_claim_can_be_taken_over(store, key):
    turn = ar.claim(store, key, "A")["claim_id"]
    expire(store, key)
    assert ar.claim(store, key, "B") == {"id": key, "status": "in_progress", "claim_id": turn}
    assert ar.detail(store, key)["worker"] == "B"
    assert lease(store, key) > 0
    with pytest.raises(WorkOrderError):
        ar.submit(store, key, "A", {"turn": turn, "app": QUESTION})
    assert ar.submit(store, key, "B", {"turn": turn, "app": QUESTION})["status"] == "needs_input"


def test_claim_without_a_lease_row_can_be_taken_over(store, key):
    ar.claim(store, key, "A")
    with store.transaction() as db:
        db.execute("DELETE FROM analysis_claims WHERE request_id=?", (key,))
    ar.claim(store, key, "B")
    assert ar.detail(store, key)["worker"] == "B"


def test_same_worker_renews_the_lease(store, key):
    ar.claim(store, key, "A")
    expire(store, key)
    past = lease(store, key)
    ar.claim(store, key, "A")
    assert lease(store, key) > past + ar.CLAIM_LEASE - 60


def test_listing_marks_stale_claims_only(store, key, b12_experiment_dict):
    other = ar.create(store, "reviewer", {"request_id": str(uuid4()), "project": {"experiment_id": b12_experiment_dict["id"]},
                                          "objective": "Another."}, ar.APP_PREFIX)["id"]
    ar.claim(store, key, "A")
    rows = {r["id"]: r for r in ar.listing(store)}
    assert "stale" not in rows[key] and "stale" not in rows[other]
    expire(store, key)
    rows = {r["id"]: r for r in ar.listing(store)}
    assert rows[key]["stale"] is True and "stale" not in rows[other]
    assert set(rows[other]) == {"id", "objective", "status", "worker", "turn", "kind"}


def test_submit_and_answer_clear_the_lease(store, key):
    turn = ar.claim(store, key, "A")["claim_id"]
    ar.submit(store, key, "A", {"turn": turn, "app": QUESTION})
    assert lease(store, key) is None
    ar.answer(store, key, "reviewer", {"turn": turn, "answer": "Use the reference."})
    assert lease(store, key) is None
    ar.claim(store, key, "A")
    assert lease(store, key) is not None
    with store.transaction() as db:
        db.execute("UPDATE drift_requests SET status='needs_input' WHERE id=?", (key,))
    ar.answer(store, key, "reviewer", {"turn": 2, "answer": "Again."})
    assert lease(store, key) is None
