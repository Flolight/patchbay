#!/usr/bin/env python3
"""Readers for Capture exports: Fixture Data CSV, glTF/GLB (CAPTURE_model) and MVR.

Standard library only. Every reader returns a list of dicts with the same keys, so
the other scripts can compare any two sources:

  identifier  Capture's fixture GUID (CSV "Identifier" = glTF identifier = MVR uuid)
  fixture     product name
  channel     console channel / FID (int or None). MVR FixtureID 0 is read as None.
  unit        unit number (str)
  universe    DMX universe (int, 1-based) or None
  address     DMX channel in that universe (int, 1-based) or None
  footprint   number of DMX channels of the mode (int) or None (MVR has no count)
  mode        DMX mode name
  layer       layer name (CSV only)
  pos_m       (x, y, z) in metres, in the source file's own axes (not converted)

Files are only read, never written.
"""
from __future__ import annotations

import csv
import json
import re
import struct
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

UNITS_TO_M = {"m": 1.0, "cm": 0.01, "mm": 0.001, "km": 1000.0, "ft": 0.3048, "'": 0.3048,
              "in": 0.0254, '"': 0.0254}
NUM_RE = re.compile(r"^\s*(-?[0-9]+(?:[.,][0-9]+)?)\s*([a-zA-Z'\"°%]*)\s*$")
MVR_SCENE = "GeneralSceneDescription.xml"
GLB_MAGIC = 0x46546C67
GLB_JSON_CHUNK = 0x4E4F534A


def parse_number(text: str | None) -> tuple[float | None, str]:
    """'-2,25m' -> (-2.25, 'm'); '' -> (None, ''). Accepts decimal comma or point."""
    if text is None or not text.strip():
        return None, ""
    match = NUM_RE.match(text)
    if not match:
        raise ValueError(f"not a number: {text!r}")
    return float(match.group(1).replace(",", ".")), match.group(2)


def parse_length_m(text: str | None) -> float | None:
    value, unit = parse_number(text)
    if value is None:
        return None
    if unit not in UNITS_TO_M:
        raise ValueError(f"unknown length unit in {text!r}")
    return value * UNITS_TO_M[unit]


def parse_int(text: str | None) -> int | None:
    value, _ = parse_number(text)
    return None if value is None else int(value)


def read_csv(path: Path) -> list[dict]:
    """Capture File > Export Fixture Data > CSV (UTF-8, CRLF, decimal commas, unit suffixes)."""
    delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    with path.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle, delimiter=delimiter))
    out = []
    for row in rows:
        pos = tuple(parse_length_m(row.get(f"Position {axis}")) for axis in "XYZ")
        out.append({
            "identifier": row.get("Identifier", ""),
            "fixture": row.get("Fixture", ""),
            "channel": parse_int(row.get("Channel")),
            "unit": row.get("Unit", ""),
            "universe": parse_int(row.get("DMX Universe")),
            "address": parse_int(row.get("DMX Channel")),
            "footprint": parse_int(row.get("DMX Channels")),
            "mode": row.get("DMX Mode", ""),
            "layer": row.get("Layer", ""),
            "pos_m": None if None in pos else tuple(round(c, 4) for c in pos),
        })
    return out


def _mat_mul(a: list[float], b: list[float]) -> list[float]:
    """Column-major 4x4 multiply (glTF convention)."""
    return [sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4)) for c in range(4) for r in range(4)]


def _node_matrix(node: dict) -> list[float]:
    if "matrix" in node:
        return [float(v) for v in node["matrix"]]
    tx, ty, tz = node.get("translation", [0, 0, 0])
    qx, qy, qz, qw = node.get("rotation", [0, 0, 0, 1])
    sx, sy, sz = node.get("scale", [1, 1, 1])
    rot = [1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy + qz * qw), 2 * (qx * qz - qy * qw), 0,
           2 * (qx * qy - qz * qw), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz + qx * qw), 0,
           2 * (qx * qz + qy * qw), 2 * (qy * qz - qx * qw), 1 - 2 * (qx * qx + qy * qy), 0,
           0, 0, 0, 1]
    for col, s in enumerate((sx, sy, sz)):
        for r in range(3):
            rot[col * 4 + r] *= s
    rot[12:15] = [tx, ty, tz]
    return rot


def _load_gltf_json(path: Path) -> dict:
    data = path.read_bytes()
    if len(data) >= 12 and struct.unpack_from("<I", data, 0)[0] == GLB_MAGIC:
        length, chunk_type = struct.unpack_from("<II", data, 12)
        if chunk_type != GLB_JSON_CHUNK:
            raise ValueError("GLB first chunk is not JSON")
        return json.loads(data[20:20 + length])
    return json.loads(data)


def read_gltf(path: Path) -> list[dict]:
    """Capture File > Export Model > glTF/GLB: nodes carrying extensions.CAPTURE_model.fixture."""
    doc = _load_gltf_json(path)
    nodes = doc.get("nodes", [])
    out: list[dict] = []
    identity = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]

    def walk(index: int, parent: list[float]) -> None:
        node = nodes[index]
        world = _mat_mul(parent, _node_matrix(node))
        ext = node.get("extensions", {}).get("CAPTURE_model", {})
        fixture = ext.get("fixture")
        if fixture:
            patch = (fixture.get("patch") or [{}])[0]
            out.append({
                "identifier": ext.get("identifier", ""),
                "fixture": f"{fixture.get('manufacturer', '')} {fixture.get('name', '')}".strip(),
                "channel": fixture.get("channel") or None,
                "unit": "",
                "universe": patch.get("universe"),
                "address": patch.get("channel"),
                "footprint": patch.get("channel_count"),
                "mode": patch.get("name", ""),
                "layer": "",
                "pos_m": tuple(round(c, 4) for c in world[12:15]),
                "circuit": fixture.get("circuit", ""),
                "note": fixture.get("note", ""),
            })
        for child in node.get("children", []):
            walk(child, world)

    scene = doc.get("scenes", [{}])[doc.get("scene", 0)] if doc.get("scenes") else {}
    roots = scene.get("nodes") or [i for i in range(len(nodes))
                                   if not any(i in n.get("children", []) for n in nodes)]
    for root in roots:
        walk(root, identity)
    return out


def _text(el: ET.Element, tag: str) -> str:
    found = el.find(tag)
    return (found.text or "").strip() if found is not None else ""


def read_mvr(path: Path) -> list[dict]:
    """MVR from Capture File > Export Model > MVR. FixtureID = Channel, first address only."""
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read(MVR_SCENE))
    out = []
    for el in root.iter():
        if el.tag.split("}")[-1] != "Fixture":
            continue
        matrix = _text(el, "Matrix")
        pos = None
        if matrix:
            offset = matrix.strip("{}").split("}{")[3]
            pos = tuple(round(float(c) / 1000.0, 4) for c in offset.split(","))
        addr_el = el.find("Addresses/Address")
        universe = address = None
        if addr_el is not None and (addr_el.text or "").strip():
            absolute = int(addr_el.text.strip())
            if absolute > 0:
                universe, address = (absolute - 1) // 512 + 1, (absolute - 1) % 512 + 1
        fid = _text(el, "FixtureID")
        out.append({
            "identifier": el.get("uuid", ""),
            "fixture": el.get("name", ""),
            "channel": int(fid) if fid.isdigit() and int(fid) > 0 else None,
            "unit": _text(el, "UnitNumber"),
            "universe": universe,
            "address": address,
            "footprint": None,
            "mode": _text(el, "GDTFMode"),
            "layer": "",
            "pos_m": pos,
        })
    return out


def read_any(path: Path) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix in (".csv", ".tsv", ".txt"):
        return read_csv(path)
    if suffix in (".gltf", ".glb"):
        return read_gltf(path)
    if suffix == ".mvr":
        return read_mvr(path)
    raise ValueError(f"unsupported file type: {path.name} (csv, gltf, glb or mvr)")
