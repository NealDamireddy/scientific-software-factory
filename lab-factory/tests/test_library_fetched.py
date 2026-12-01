import pytest

from labfactory import investigations, library, procedure_drafts as drafts
from labfactory.context import experiment_from_dict, lab_from_dict

URL = "https://europepmc.org/article/MED/123"
TITLE = "Caffeine determination in soft drinks by UV spectrophotometry"
TEXT = "Dilute the sample and read absorbance at 273 nm."


@pytest.fixture
def order(store, uvvis_lab_dict, b12_experiment_dict):
    store.put_lab(lab_from_dict(uvvis_lab_dict))
    exp = experiment_from_dict(b12_experiment_dict)
    store.put_experiment(exp)
    return drafts.create(store, exp.id, "Reviewer")


def fetched(store, text=TEXT, lab_id="lab-a", url=URL, title=TITLE):
    return library.add_fetched(
        store, "Ana", lab_id=lab_id, kind="paper", title=title, origin=url, connector="europepmc",
        licence="CC-BY", retrieved_at="2026-12-01T00:00:00Z", text=text)


def test_add_fetched_sets_origin_kind_and_provenance(store):
    entry = fetched(store)
    assert entry["origin"] == URL and entry["kind"] == "paper"
    assert entry["source_id"] == library.fetched_source_id(URL)
    assert entry["source_id"].startswith("fetched-") and len(entry["source_id"]) == len("fetched-") + 16
    assert entry["scope"] == "lab:lab-a"
    row = store.connection.execute(
        "SELECT connector, licence, retrieved_at FROM library_provenance WHERE entry_id = ?",
        (entry["id"],)).fetchone()
    assert tuple(row) == ("europepmc", "CC-BY", "2026-12-01T00:00:00Z")


def test_add_fetched_same_text_twice_is_one_revision(store):
    first = fetched(store)
    second = fetched(store)
    assert second["id"] == first["id"] and second["revision"] == 1
    assert store.connection.execute("SELECT COUNT(*) FROM library_provenance").fetchone()[0] == 1


def test_pin_stops_at_byte_limit(store, order):
    entries = [library.add(store, "Ana", f"{n} " + "x" * (200 * 1024 - 2), lab_id="lab-a",
                           title=f"Source {n}") for n in range(3)]
    skipped = library.pin(store, order.id, entries)
    assert [e["id"] for e in skipped] == [entries[2]["id"]]
    assert len(library.pinned(store, order.id)) == 2


def test_fetched_entry_is_offered_at_intake(store):
    entry = fetched(store)
    chosen = investigations._library_entries(store, "lab-a", None, "Measure caffeine in soft drinks by UV")
    assert entry["document_id"] in [e["document_id"] for e in chosen]
