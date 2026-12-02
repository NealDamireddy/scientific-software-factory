import sqlite3
import threading

from labfactory.store import Store


def _columns(store, table):
    return {r["name"] for r in store.connection.execute(f"PRAGMA table_info({table})")}


def test_new_store_has_sourcing_columns(tmp_path):
    store = Store(tmp_path / "s.sqlite3")
    assert {"stage", "source_tier"} <= _columns(store, "procedure_author_jobs")


def _old_database(path):
    Store(path).close()
    raw = sqlite3.connect(path)
    raw.executescript("""
      CREATE TABLE j2 AS SELECT work_order_id, token, expires FROM procedure_author_jobs;
      DROP TABLE procedure_author_jobs; ALTER TABLE j2 RENAME TO procedure_author_jobs;""")
    raw.close()


def test_old_database_gains_columns_on_open(tmp_path):
    path = tmp_path / "old.sqlite3"
    _old_database(path)
    store = Store(path)
    assert {"stage", "source_tier"} <= _columns(store, "procedure_author_jobs")


def test_old_database_opened_by_many_threads_at_once_gains_columns(tmp_path):
    for trial in range(10):
        path = tmp_path / f"race-{trial}.sqlite3"
        _old_database(path)
        start, errors = threading.Barrier(8), []

        def open_store():
            start.wait()
            try:
                Store(path).close()
            except Exception as error:  # noqa: BLE001 - collected and asserted below
                errors.append(error)

        threads = [threading.Thread(target=open_store) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        with Store(path) as store:
            assert {"stage", "source_tier"} <= _columns(store, "procedure_author_jobs")


def test_sourcing_tables_exist(tmp_path):
    names = {r["name"] for r in Store(tmp_path / "s.sqlite3").connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"procedure_source_candidates", "procedure_source_attempts", "library_provenance",
            "step_signoffs", "memory_release_provenance"} <= names
