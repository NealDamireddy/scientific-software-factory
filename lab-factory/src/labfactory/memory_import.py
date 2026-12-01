from __future__ import annotations

import hashlib
import io
import tempfile
import warnings
import zipfile
import zlib
from pathlib import Path, PurePosixPath

from .context import ContextError
from .memory import (LabMemoryError, add_node, get_node, instrument_node, link, node_id, person_name,
                     require_own_memory)
from .store import Store

MAX_UPLOAD = 4 * 1024 * 1024
MAX_UNPACKED = 50 * 1024 * 1024
MAX_MEMBERS = 5000
_HINT = "Install labfactory[importers] to import instrument files."
_MODEL_KEYS = ("model number", "equipment serial number", "device identifier")


def _walk(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key, item
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


def _asm_metadata(asm: dict) -> dict:
    found: dict[str, list] = {}
    measurements = 0
    for key, value in _walk(asm):
        if key == "measurement document" and isinstance(value, list):
            measurements += len(value)
        elif key in ("measurement time", "device type", "detection type", "sample identifier", *_MODEL_KEYS):
            if isinstance(value, str):
                found.setdefault(key, []).append(value)
        elif key == "detector wavelength setting" and isinstance(value, dict) and value.get("unit") == "nm":
            found.setdefault(key, []).append(value.get("value"))
        if isinstance(value, dict) and isinstance(value.get("unit"), str) and "value" in value:
            found.setdefault("unit", []).append(value["unit"])

    def unique(key):
        return list(dict.fromkeys(found.get(key, [])))

    manifest = asm.get("$asm.manifest")
    return {
        "manifest": manifest if isinstance(manifest, (str, dict)) else None,
        "measurements": measurements,
        "measurement_times": sorted(unique("measurement time")),
        "device_type": (unique("device type") or [None])[0],
        "detection_type": (unique("detection type") or [None])[0],
        "wavelengths_nm": sorted(w for w in unique("detector wavelength setting") if isinstance(w, (int, float))),
        "units": sorted(unique("unit")),
        "samples": unique("sample identifier")[:20],
        "models": [m for key in _MODEL_KEYS for m in unique(key)],
    }


def _parse_asm(filename: str, data: bytes, vendor: str) -> tuple[str, dict]:
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=DeprecationWarning, module=r"allotropy(\.|$)")
        return _parse_asm_quiet(filename, data, vendor)


def _parse_asm_quiet(filename: str, data: bytes, vendor: str) -> tuple[str, dict]:
    try:
        from allotropy.parser_factory import Vendor
        from allotropy.to_allotrope import allotrope_from_io
    except ImportError:
        raise LabMemoryError(_HINT) from None
    if vendor not in Vendor.__members__:
        raise ContextError(f"unknown vendor {vendor}")
    try:
        # allotropy caches a jsonschema validator whose resolver breaks on reuse with jsonschema>=4.18
        # (the lock overrides allotropy's <4.18 cap so mcp can resolve); a fresh validator per call works.
        from allotropy.allotrope import schemas
        getattr(schemas, "_validator_cache", {}).clear()
        asm = allotrope_from_io(io.BytesIO(data), filename, Vendor[vendor])
    except Exception as exc:
        raise ContextError(f"Could not read {filename} as {vendor}: {str(exc)[:300]}") from None
    return f"allotropy:{vendor}", _asm_metadata(asm)


def _extract(archive: zipfile.ZipFile, dest: Path) -> Path:
    infos = archive.infolist()
    if len(infos) > MAX_MEMBERS:
        raise ContextError("The archive has too many files.")
    tops = set()
    for info in infos:
        name = info.filename
        parts = PurePosixPath(name).parts
        if (not parts or name.startswith(("/", "\\")) or "\\" in name or ".." in parts or ":" in parts[0]):
            raise ContextError(f"Unsafe path in archive: {name!r}")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise ContextError("The archive contains a symlink.")
        if len(parts) == 1 and not info.is_dir():
            raise ContextError("Files must sit inside one .D or .raw directory.")
        tops.add(parts[0])
    if sum(info.file_size for info in infos) > MAX_UNPACKED:
        raise ContextError("The archive is larger than 50 MB uncompressed.")
    if len(tops) != 1 or next(iter(tops)).rsplit(".", 1)[-1].lower() not in ("d", "raw") or "." not in next(iter(tops)):
        raise ContextError("The archive must hold exactly one .D or .raw directory.")
    root = dest.resolve()
    total = 0
    try:
        for info in infos:
            target = (root / info.filename).resolve()
            if root != target and root not in target.parents:
                raise ContextError(f"Unsafe path in archive: {info.filename!r}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, open(target, "wb") as out:
                while chunk := source.read(1024 * 1024):
                    total += len(chunk)
                    if total > MAX_UNPACKED:
                        raise ContextError("The archive is larger than 50 MB uncompressed.")
                    out.write(chunk)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError, OSError, zlib.error):
        raise ContextError("The archive could not be extracted.") from None
    return root / next(iter(tops))


def _scalar(value):
    return value if isinstance(value, (str, int, float, bool)) or value is None else str(value)


def _parse_rainbow(data: bytes) -> tuple[str, dict]:
    try:
        import rainbow
    except ImportError:
        raise LabMemoryError(_HINT) from None
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ContextError("The file is not a valid zip archive.") from None
    with archive, tempfile.TemporaryDirectory(prefix="labfactory-import-") as tmp:
        directory = _extract(archive, Path(tmp))
        try:
            read = rainbow.read(str(directory))
        except Exception as exc:
            raise ContextError(f"Could not read the instrument directory: {str(exc)[:300]}") from None
        signals = [{"name": _scalar(f.name), "detector": _scalar(f.detector),
                    **{k: _scalar(f.metadata.get(k)) for k in ("method", "instrument", "unit", "signal")}}
                   for f in read.datafiles]
        if not signals:
            raise ContextError("No instrument signals were found in the archive.")
        meta = read.metadata or {}
    return "rainbow", {"vendor": _scalar(meta.get("vendor")), "date": _scalar(meta.get("date")),
                       "vialpos": _scalar(meta.get("vialpos")), "signals": signals}


def import_file(store: Store, lab_id: str, actor: str, filename: str, data: bytes,
                vendor: str | None = None, instrument_id: str | None = None) -> dict:
    actor = person_name(actor)
    if not isinstance(filename, str) or not filename.strip() or len(filename) > 255 or not filename.isprintable():
        raise ContextError("filename must be 1-255 printable characters")
    if vendor is not None and not isinstance(vendor, str):
        raise ContextError("vendor must be text")
    if len(data) > MAX_UPLOAD:
        raise ContextError("Instrument files can be at most 4 MB.")
    lab, _ = store.get_lab(lab_id)
    require_own_memory(store, lab_id)
    if instrument_id is not None and lab.instrument(instrument_id) is None:
        raise ContextError(f"unknown instrument {instrument_id} in lab {lab_id}")
    if vendor:
        fmt, metadata = _parse_asm(filename, data, vendor)
    elif filename.lower().endswith(".zip"):
        fmt, metadata = _parse_rainbow(data)
    else:
        raise ContextError("Choose an instrument export format.")
    digest = hashlib.sha256(data).hexdigest()
    match = "given" if instrument_id else "unconfirmed"
    if instrument_id is None:
        models = {str(m).lower() for m in metadata.get("models") or []}
        candidates = [i.id for i in lab.instruments if i.model.lower() in models]
        if len(candidates) == 1:
            instrument_id, match = candidates[0], "model"
    body = {"format": fmt, "filename": filename, "file_digest": digest, "metadata": metadata,
            "instrument_match": match}
    with store.transaction() as db:
        created = db.execute("SELECT 1 FROM memory_nodes WHERE id=?",
                             (node_id(lab_id, "run", "import", digest),)).fetchone() is None
        db.execute("INSERT INTO memory_files (digest, name, size, data) VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                   (digest, filename, len(data), data))
        node = add_node(db, lab_id=lab_id, kind="run", body=body, actor=actor, source_kind="import",
                        source_ref=digest, ref=filename, source_digest=digest)
        linked = db.execute("SELECT 1 FROM memory_edges WHERE src=? AND kind='uses_instrument'",
                            (node,)).fetchone() is not None
        if instrument_id is not None and not linked:
            link(db, node, instrument_node(db, lab_id, instrument_id), "uses_instrument")
        result = get_node(db, node)
        if not created and instrument_id is not None and not linked:
            # The body keeps what was recorded first; the response says the run is now linked.
            result["linked_instrument"] = instrument_id
        return result
