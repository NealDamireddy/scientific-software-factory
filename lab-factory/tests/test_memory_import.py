import base64
import builtins
import io
import json
import zipfile
from pathlib import Path

import pytest

from labfactory import context, memory, memory_import
from labfactory.context import ContextError
from labfactory.store import Store
from test_memory_api import LAB, client, lab  # noqa: F401  (fixtures)

FIXTURES = Path(__file__).parent / "fixtures" / "memory"


@pytest.fixture
def lab_store(store, uvvis_lab_dict):
    store.put_lab(context.lab_from_dict(uvvis_lab_dict))
    return store


def _brown_zip(prefix="brown.D") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for path in (FIXTURES / "brown.D").rglob("*"):
            if path.is_file():
                z.write(path, f"{prefix}/{path.relative_to(FIXTURES / 'brown.D')}")
    return out.getvalue()


def _zip(**members) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name.replace("__", "/"), data)
    return out.getvalue()


def _visionlite():
    return (FIXTURES / "visionlite_fixed.csv").read_bytes()


def test_import_visionlite_csv(lab_store):
    pytest.importorskip("allotropy")
    node = memory_import.import_file(lab_store, "emory-biophys", "Ada", "v.csv", _visionlite(),
                                     vendor="THERMO_FISHER_VISIONLITE")
    assert node["kind"] == "run" and node["status"] == "observed" and node["verified"] is False
    assert node["source"]["kind"] == "import"
    body = node["body"]
    assert body["format"] == "allotropy:THERMO_FISHER_VISIONLITE"
    assert body["file_digest"] == node["source"]["ref"] and body["instrument_match"] == "unconfirmed"
    assert body["metadata"]["wavelengths_nm"] == [500.0]
    assert len(body["metadata"]["samples"]) == 3
    assert body["metadata"]["measurements"] == 3
    row = lab_store.connection.execute("SELECT size FROM memory_files WHERE digest=?", (body["file_digest"],)).fetchone()
    assert row["size"] == len(_visionlite())


def test_import_agilent_d_zip(lab_store):
    pytest.importorskip("rainbow")
    node = memory_import.import_file(lab_store, "emory-biophys", "Ada", "brown.D.zip", _brown_zip())
    assert node["body"]["format"] == "rainbow"
    signal = node["body"]["metadata"]["signals"][0]
    assert (signal["method"], signal["instrument"], signal["unit"]) == ("DD-ALK6B.M", "LC", "mAU")
    assert node["body"]["metadata"]["vendor"] == "Agilent"


def test_import_links_given_instrument(lab_store):
    pytest.importorskip("allotropy")
    node = memory_import.import_file(lab_store, "emory-biophys", "Ada", "v.csv", _visionlite(),
                                     vendor="THERMO_FISHER_VISIONLITE", instrument_id="uvvis-1")
    assert node["body"]["instrument_match"] == "given"
    edges = lab_store.connection.execute("SELECT dst, kind FROM memory_edges WHERE src=?", (node["id"],)).fetchall()
    assert [(e["dst"], e["kind"]) for e in edges] == [(memory.node_id("emory-biophys", "instrument", "lab", "uvvis-1"),
                                                      "uses_instrument")]
    with pytest.raises(ContextError):
        memory_import.import_file(lab_store, "emory-biophys", "Ada", "v.csv", _visionlite(),
                                  vendor="THERMO_FISHER_VISIONLITE", instrument_id="nope")


def test_import_links_instrument_by_model(lab_store, monkeypatch):
    monkeypatch.setattr(memory_import, "_parse_asm", lambda *a: ("allotropy:X", {"models": ["sp-550"]}))
    node = memory_import.import_file(lab_store, "emory-biophys", "Ada", "v.csv", b"x", vendor="X")
    assert node["body"]["instrument_match"] == "model"
    assert lab_store.connection.execute("SELECT COUNT(*) FROM memory_edges WHERE src=? AND kind='uses_instrument'",
                                        (node["id"],)).fetchone()[0] == 1


def _zip_raw(members) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return out.getvalue()


@pytest.mark.parametrize("members", [
    {"brown.D/../evil": "x"},
    {"/abs/brown.D/x.ch": "x"},
    {"a.D/x": "x", "b.D/x": "x"},
    {"notadir.txt": "x"},
    {"brown.D/x": "x", "stray.txt": "x"},
])
def test_zip_rejects_unsafe_members(lab_store, members):
    pytest.importorskip("rainbow")
    with pytest.raises(ContextError):
        memory_import.import_file(lab_store, "emory-biophys", "Ada", "x.zip", _zip_raw(members))


def test_zip_rejects_oversize_and_symlink(lab_store):
    pytest.importorskip("rainbow")
    bomb = _zip(**{"brown.D__zeros.ch": b"\0" * (51 * 1024 * 1024)})
    assert len(bomb) < 4 * 1024 * 1024
    with pytest.raises(ContextError, match="50 MB"):
        memory_import.import_file(lab_store, "emory-biophys", "Ada", "x.zip", bomb)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        info = zipfile.ZipInfo("brown.D/link")
        info.external_attr = 0o120777 << 16
        z.writestr(info, "/etc/passwd")
    with pytest.raises(ContextError, match="symlink"):
        memory_import.import_file(lab_store, "emory-biophys", "Ada", "x.zip", out.getvalue())


def test_rejects_oversize_upload_and_unknown_format(lab_store):
    with pytest.raises(ContextError):
        memory_import.import_file(lab_store, "emory-biophys", "Ada", "x.zip", b"0" * (4 * 1024 * 1024 + 1))
    with pytest.raises(ContextError, match="Choose an instrument export format."):
        memory_import.import_file(lab_store, "emory-biophys", "Ada", "x.bin", b"abc")


def test_rejects_unknown_vendor(lab_store):
    pytest.importorskip("allotropy")
    with pytest.raises(ContextError):
        memory_import.import_file(lab_store, "emory-biophys", "Ada", "x.csv", b"abc", vendor="NOT_A_VENDOR")


def test_import_without_readers_reports_install_hint(lab_store, monkeypatch):
    real = builtins.__import__

    def fake(name, *args, **kwargs):
        if name.split(".")[0] in ("allotropy", "rainbow"):
            raise ImportError(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake)
    for filename, vendor in (("v.csv", "THERMO_FISHER_VISIONLITE"), ("x.zip", None)):
        with pytest.raises(memory.LabMemoryError, match=r"Install labfactory\[importers\]"):
            memory_import.import_file(lab_store, "emory-biophys", "Ada", filename,
                                      _brown_zip() if vendor is None else b"x", vendor=vendor)


def test_import_api_roundtrip(lab):
    pytest.importorskip("allotropy")
    body = {"filename": "v.csv", "content_base64": base64.b64encode(_visionlite()).decode(),
            "vendor": "THERMO_FISHER_VISIONLITE", "instrument_id": "uvvis-1"}
    response = lab.post(f"/api/memory/labs/{LAB}/imports", json=body)
    assert response.status_code == 201, response.text
    assert response.json()["body"]["metadata"]["wavelengths_nm"] == [500.0]
    assert lab.post(f"/api/memory/labs/{LAB}/imports", json={**body, "content_base64": "!!!"}).status_code == 400
    assert lab.post(f"/api/memory/labs/{LAB}/imports", json={**body, "extra": 1}).status_code == 400
    assert lab.post(f"/api/memory/labs/{LAB}/imports", json={"filename": "x.bin", "content_base64": "YWJj"}).status_code == 400


def test_cli_imports_directory_and_file(tmp_path, capsys):
    pytest.importorskip("rainbow")
    pytest.importorskip("allotropy")
    from labfactory.cli import main
    db = str(tmp_path / "cli.db")
    assert main(["--db", db, "lab", "put", str(Path(__file__).parents[1] / "examples" / "uvvis-lab.json")]) == 0
    capsys.readouterr()
    assert main(["--db", db, "memory", "import", "emory-biophys", str(FIXTURES / "brown.D"), "--by", "Ada"]) == 0
    assert json.loads(capsys.readouterr().out)["body"]["format"] == "rainbow"
    assert main(["--db", db, "memory", "import", "emory-biophys", str(FIXTURES / "visionlite_fixed.csv"),
                 "--vendor", "THERMO_FISHER_VISIONLITE", "--instrument", "uvvis-1", "--by", "Ada"]) == 0
    assert json.loads(capsys.readouterr().out)["body"]["instrument_match"] == "given"
    assert main(["--db", db, "memory", "import", "emory-biophys", str(FIXTURES / "visionlite_fixed.csv"), "--by", "Ada"]) == 1


def test_zip_extraction_failures_are_domain_errors(lab_store):
    pytest.importorskip("rainbow")
    collision = _zip_raw({"a.D/x": "x", "a.D/x/y": "y"})
    encrypted = _zip_raw({"a.D/x.ch": "secret"})
    for header, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):  # set the encrypted flag in both headers
        at = encrypted.index(header) + offset
        encrypted = encrypted[:at] + bytes([encrypted[at] | 1]) + encrypted[at + 1:]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
        z.writestr("a.D/x.ch", b"payload-bytes")
    corrupt = out.getvalue().replace(b"payload-bytes", b"payload-bytez")
    for data in (collision, encrypted, corrupt):
        with pytest.raises(ContextError, match="could not be extracted"):
            memory_import.import_file(lab_store, "emory-biophys", "Ada", "x.zip", data)


def test_reimport_does_not_add_edges_to_linked_node(lab_store, uvvis_lab_dict):
    pytest.importorskip("allotropy")
    data = {**uvvis_lab_dict, "instruments": [*uvvis_lab_dict["instruments"],
                                              {**uvvis_lab_dict["instruments"][0], "id": "uvvis-2"}]}
    lab_store.put_lab(context.lab_from_dict(data))
    args = (lab_store, "emory-biophys", "Ada", "v.csv", _visionlite())
    first = memory_import.import_file(*args, vendor="THERMO_FISHER_VISIONLITE", instrument_id="uvvis-1")
    second = memory_import.import_file(*args, vendor="THERMO_FISHER_VISIONLITE", instrument_id="uvvis-2")
    assert second["id"] == first["id"] and second["body"]["instrument_match"] == "given"
    assert "linked_instrument" not in second
    assert lab_store.connection.execute("SELECT COUNT(*) FROM memory_edges WHERE src=?", (first["id"],)).fetchone()[0] == 1


def test_reimport_with_instrument_links_unconfirmed_run(lab_store):
    pytest.importorskip("allotropy")
    first = memory_import.import_file(lab_store, "emory-biophys", "Ada", "v.csv", _visionlite(),
                                      vendor="THERMO_FISHER_VISIONLITE")
    assert first["body"]["instrument_match"] == "unconfirmed" and "linked_instrument" not in first
    again = memory_import.import_file(lab_store, "emory-biophys", "Bo", "v.csv", _visionlite(),
                                      vendor="THERMO_FISHER_VISIONLITE", instrument_id="uvvis-1")
    assert again["id"] == first["id"] and again["body"] == first["body"] and again["linked_instrument"] == "uvvis-1"
    edges = lab_store.connection.execute("SELECT dst, kind FROM memory_edges WHERE src=?", (first["id"],)).fetchall()
    assert [(e["dst"], e["kind"]) for e in edges] == [(memory.node_id("emory-biophys", "instrument", "lab", "uvvis-1"),
                                                      "uses_instrument")]
    third = memory_import.import_file(lab_store, "emory-biophys", "Bo", "v.csv", _visionlite(),
                                      vendor="THERMO_FISHER_VISIONLITE", instrument_id="uvvis-1")
    assert "linked_instrument" not in third
