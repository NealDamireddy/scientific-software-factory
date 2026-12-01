import asyncio
import json

import pytest

from labfactory import memory
from labfactory.context import lab_from_dict
from labfactory.mcp_server import build_server
from labfactory.store import Store

LAB = "emory-biophys"


@pytest.fixture
def db(tmp_path, uvvis_lab_dict):
    path = tmp_path / "mem.db"
    with Store(path) as store:
        store.put_lab(lab_from_dict(uvvis_lab_dict))
        memory.add_steward(store, LAB, "pi", "pi")
        with store.transaction() as conn:
            instrument = memory.instrument_node(conn, LAB, "uvvis-1")
        for text in ("Warm the lamp.", "Odd drift today."):
            note = memory.add_note(store, LAB, "tech", text, about=(instrument,))
        memory.promote(store, note["id"], "pi")
        memory.add_convention(store, LAB, "tech", "Label every cuvette.")
    return str(path)


def call(db, args):
    server = build_server(db)
    result = asyncio.run(server.call_tool("get_lab_memory", args))
    content = result[0] if isinstance(result, tuple) else result
    return json.loads(content[0].text)


def test_get_lab_memory_overview_and_node(db):
    overview = call(db, {"lab_id": LAB})
    assert overview["lab_id"] == LAB and "nodes" not in overview
    assert overview["instruments"][0]["id"] == "uvvis-1"
    node = overview["instruments"][0]["node_id"]
    detail = call(db, {"lab_id": LAB, "node_id": node})
    assert detail["node"]["kind"] == "instrument"
    assert {e["node"]["kind"] for e in detail["edges"]} == {"note"}
    assert all(e["node"]["verified"] in (True, False) for e in detail["edges"])


def test_kind_filter_newest_first_and_validated(db):
    notes = call(db, {"lab_id": LAB, "kind": "note"})["nodes"]
    assert [n["body"]["text"] for n in notes] == ["Odd drift today.", "Warm the lamp."]
    assert call(db, {"lab_id": LAB, "kind": "bogus"})["error"].startswith("kind must be one of")


def test_node_from_another_lab_is_not_found(db):
    node = memory.node_id(LAB, "instrument", "lab", "uvvis-1")
    assert "unknown memory node" in call(db, {"lab_id": "other-lab", "node_id": node})["error"]


def test_only_lab_memory_turns_context_errors_into_results(tmp_path, monkeypatch):
    from labfactory import agent, analysis_requests
    from labfactory.context import ContextError

    def broken(*args):
        raise ContextError("bad input")
    monkeypatch.setattr(analysis_requests, "listing", broken)
    with Store(tmp_path / "x.db") as store:
        tools = agent.AgentTools(store)
        with pytest.raises(ContextError):
            tools.list_work_orders()
        assert tools.get_lab_memory("emory-biophys", kind="bogus")["error"].startswith("kind must be one of")
