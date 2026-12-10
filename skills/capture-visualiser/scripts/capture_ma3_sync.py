#!/usr/bin/env python3
"""Compare a Capture project with a grandMA3 show: FIDs, DMX addresses and positions, and propose
FID/patch values for Capture fixtures that have none.

Read-only on both sides. Matches fixtures by FID (Capture Channel = grandMA3 FID).

Capture side, one of:
  --capture-live         live over CITP/CAEX (announces universes --sdmx so the patch is reported)
  --capture FILE         a Capture export: Fixture Data CSV, glTF/GLB or MVR
grandMA3 side, one of:
  --ma3-live             run a read-only Lua probe in the show OPEN in grandMA3 onPC, over OSC
                         (only Get calls, no Cmd). Gives FID, name, patch and position.
  --ma3-tsv FILE         a TSV written by that probe earlier (see --print-ma3-probe)
  --ma3-json FILE        {"patch": [{"fid": 101, "name": "...", "address": "1.001"}, ...]}
                         optionally with "positions": {"101": [x, y, z]}

Positions are compared in grandMA3 axes (X right, Y upstage, Z up, metres). MVR uses the same
axes; CAEX and CSV positions (Y up, Z downstage) are converted.

Usage:
  python3 capture_ma3_sync.py --capture export.mvr --ma3-live [--proposals-csv out.csv]
  python3 capture_ma3_sync.py --capture-live --ma3-tsv probe.tsv [--json report.json]
  python3 capture_ma3_sync.py --print-ma3-probe OUT.tsv   # print the Lua probe
Exit 0 when in sync, 1 when differences are found.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from capture_formats import read_any  # noqa: E402

PROBE_LUA = """-- Read-only: writes every fixture's FID, POSX/Y/Z (m), name and patch to a TSV. Only Get calls, no Cmd.
local f = io.open('{out}', 'w')
local function g(o, k) local ok, v = pcall(function() return o:Get(k) end); if ok then return v end end
local function fx(o)
  if not o then return end
  local fid = o.fid
  if fid and tonumber(fid) then
    f:write(fid, '\\t', tostring(g(o, 'POSX')), '\\t', tostring(g(o, 'POSY')), '\\t', tostring(g(o, 'POSZ')),
            '\\t', tostring(o.name), '\\t', tostring(g(o, 'Patch') or ''), '\\n')
  end
  for i = 1, o:Count() do fx(o:Ptr(i)) end
end
local ok, err = pcall(function()
  local st = Patch().Stages
  for si = 1, st:Count() do
    local fl = st:Ptr(si).Fixtures
    for i = 1, fl:Count() do fx(fl:Ptr(i)) end
  end
end)
f:write('DONE\\t', tostring(ok), '\\t', tostring(err), '\\n') f:close()
"""


# ---------- grandMA3 side ----------
def _osc_string(text: str) -> bytes:
    raw = text.encode("utf-8") + b"\0"
    return raw + b"\0" * (-len(raw) % 4)


def osc_message(address: str, arg: str) -> bytes:
    """Minimal OSC 1.0 message with one string argument (no python-osc needed)."""
    return _osc_string(address) + _osc_string(",s") + _osc_string(arg)


def run_ma3_probe(osc_host: str = "127.0.0.1", osc_port: int = 8000, timeout: float = 30) -> Path:
    """Run the read-only probe in the show open in grandMA3 onPC (OSC /cmd LuaFile). Returns the TSV.

    Needs onPC's OSC input on osc_port with 'Receive Command' on, and no dialog on screen.
    """
    if osc_host in ("127.0.0.1", "localhost") and shutil.which("lsof"):
        listening = subprocess.run(["lsof", "-nP", f"-iUDP:{osc_port}"], capture_output=True, text=True, timeout=10)
        if "app_gma3" not in listening.stdout and "grandMA3" not in listening.stdout:
            raise RuntimeError(f"grandMA3 onPC is not listening on UDP {osc_port}: is onPC open, with OSC input "
                               "enabled (Menu > In & Out > OSC)?")
    work = Path(tempfile.mkdtemp(prefix="capture_ma3_probe_"))
    out, lua = work / "ma3.tsv", work / "probe.lua"
    lua.write_text(PROBE_LUA.format(out=out))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(osc_message("/cmd", f'LuaFile "{lua}"'), (osc_host, osc_port))
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(0.5)
        if out.exists() and "DONE" in out.read_text(errors="replace"):
            last = out.read_text().strip().splitlines()[-1].split("\t")
            if len(last) > 1 and last[1] != "true":
                raise RuntimeError(f"grandMA3 probe failed: {last}")
            return out
    raise RuntimeError("grandMA3 did not run the probe. Is onPC open, with OSC input on port "
                       f"{osc_port} (Receive Command) and no dialog on screen?")


def _addr(text: str) -> tuple[int | None, int | None]:
    universe, _, channel = (text or "").strip().partition(".")
    if universe.isdigit() and channel.isdigit() and int(channel) > 0:
        return int(universe), int(channel)
    return None, None


def read_ma3_tsv(path: Path) -> tuple[list[dict], dict[int, tuple]]:
    """Probe TSV: fid, x, y, z, name, patch. Rows without a number in column 1 are skipped."""
    fixtures, positions = [], {}
    for line in path.read_text().splitlines():
        parts = line.split("\t")
        if len(parts) < 4 or not parts[0].strip().isdigit():
            continue
        fid = int(parts[0])
        try:
            positions[fid] = tuple(round(float(v), 4) for v in parts[1:4])
        except ValueError:
            pass
        universe, address = _addr(parts[5] if len(parts) > 5 else "")
        fixtures.append({"fid": fid, "name": parts[4] if len(parts) > 4 else "", "universe": universe, "address": address})
    return fixtures, positions


def read_ma3_json(path: Path) -> tuple[list[dict], dict[int, tuple]]:
    data = json.loads(path.read_text())
    fixtures = []
    for p in data["patch"]:
        if p.get("fid") is None or p.get("depth", 1) < 1:
            continue
        universe, address = _addr(p.get("address", ""))
        fixtures.append({"fid": int(p["fid"]), "name": p.get("name", ""), "universe": universe, "address": address})
    positions = {int(k): tuple(v) for k, v in data.get("positions", {}).items()}
    return fixtures, positions


# ---------- Capture side ----------
def capture_from_file(path: Path) -> tuple[list[dict], str]:
    """Return fixtures with pos_ma3 in grandMA3 axes, plus a note on the source."""
    fixtures = read_any(path)
    mvr = path.suffix.lower() == ".mvr"
    out = []
    for f in fixtures:
        pos = f["pos_m"]
        if pos and not mvr:  # CSV and glTF are Y-up; assume Z downstage, as in CAEX
            pos = (pos[0], -pos[2], pos[1])
        out.append({**f, "pos_ma3": pos})
    return out, f"{path.name} (MVR, same axes as grandMA3)" if mvr else \
        f"{path.name} (converted from Y-up/Z-downstage; check the export's axis setting)"


def capture_live(sdmx: list[int]) -> tuple[list[dict], str]:
    from caex_peer import read_fixtures
    data = read_fixtures(sdmx=sdmx)
    out = []
    for f in data["fixtures"]:
        x, y, z = f["position"]
        out.append({"identifier": f["identifier"], "fixture": f"{f['manufacturer']} {f['fixture']}",
                    "channel": f["channel"] or None,
                    "universe": f["universe"] if f["patched"] else None,
                    "address": f["address"] if f["patched"] else None,
                    "pos_ma3": (round(x, 4), round(-z, 4), round(y, 4))})
    return out, f"live CAEX, project {data['show']!r}"


# ---------- comparison ----------
def addr_text(universe: int | None, address: int | None) -> str:
    return f"{universe}.{address}" if universe and address else "-"


def compare(capture: list[dict], ma3: list[dict], positions: dict, tol: float) -> dict:
    cap_by_fid: dict[int, list[dict]] = {}
    for f in capture:
        if f["channel"]:
            cap_by_fid.setdefault(int(f["channel"]), []).append(f)
    ma3_by_fid = {m["fid"]: m for m in ma3}
    report = {"in_sync": [], "address_mismatch": [], "position_mismatch": [], "only_in_ma3": [],
              "only_in_capture": [], "duplicate_fid_in_capture": [], "capture_patched_without_fid": [],
              "ma3_unpatched": []}
    for fid, items in sorted(cap_by_fid.items()):
        if len(items) > 1:
            report["duplicate_fid_in_capture"].append({"fid": fid, "fixtures": [i["fixture"] for i in items]})
    for fid, m in sorted(ma3_by_fid.items()):
        items = cap_by_fid.get(fid)
        if not items and not m["address"]:  # grouping fixtures, house lights, unpatched units
            report["ma3_unpatched"].append({"fid": fid, "ma3": m["name"]})
            continue
        if not items:
            report["only_in_ma3"].append({"fid": fid, "ma3": m["name"], "ma3_addr": addr_text(m["universe"], m["address"])})
            continue
        c = items[0]
        row = {"fid": fid, "ma3": m["name"], "capture": c["fixture"],
               "ma3_addr": addr_text(m["universe"], m["address"]), "capture_addr": addr_text(c["universe"], c["address"])}
        ok = True
        if row["ma3_addr"] != row["capture_addr"]:
            report["address_mismatch"].append(row)
            ok = False
        if fid in positions and c.get("pos_ma3"):
            dist = math.dist(positions[fid], c["pos_ma3"])
            if dist > tol:
                report["position_mismatch"].append({**row, "distance_m": round(dist, 3),
                                                    "ma3_pos": positions[fid], "capture_pos": c["pos_ma3"]})
                ok = False
        if ok:
            report["in_sync"].append(fid)
    for fid, items in sorted(cap_by_fid.items()):
        if fid not in ma3_by_fid:
            report["only_in_capture"].append({"fid": fid, "capture": items[0]["fixture"],
                                              "capture_addr": addr_text(items[0]["universe"], items[0]["address"])})
    for c in capture:
        if not c["channel"] and c["address"]:
            report["capture_patched_without_fid"].append({"capture": c["fixture"],
                                                          "capture_addr": addr_text(c["universe"], c["address"])})
    return report


def propose_assignments(report: dict, capture: list[dict], ma3: list[dict], positions: dict,
                        max_distance: float = 0.3) -> list[dict]:
    """For grandMA3 FIDs missing in Capture, find the Capture fixture without a Channel at the same
    plan position (x/y, nearest first, one-to-one). Height is reported, not matched."""
    ma3_by_fid = {m["fid"]: m for m in ma3}
    free = [c for c in capture if not c["channel"] and c.get("pos_ma3")]
    pairs = []
    for row in report["only_in_ma3"]:
        fid = row["fid"]
        if fid not in positions:
            continue
        for c in free:
            d = math.dist(positions[fid][:2], c["pos_ma3"][:2])
            if d <= max_distance:
                pairs.append((d, fid, c))
    used_fid, used_cap, proposals = set(), set(), []
    for d, fid, c in sorted(pairs, key=lambda p: p[0]):
        if fid in used_fid or c["identifier"] in used_cap:
            continue
        used_fid.add(fid)
        used_cap.add(c["identifier"])
        m = ma3_by_fid[fid]
        proposals.append({"fid": fid, "ma3": m["name"], "ma3_addr": addr_text(m["universe"], m["address"]),
                          "identifier": c["identifier"], "capture": c["fixture"],
                          "plan_distance_m": round(d, 3), "height_diff_m": round(c["pos_ma3"][2] - positions[fid][2], 3)})
    return sorted(proposals, key=lambda p: p["fid"])


def write_proposals_csv(proposals: list[dict], path: Path) -> None:
    """Changes file for build_import_csv.py --changes (Identifier, Channel, DMX Universe, DMX Channel)."""
    import csv
    if path.exists():
        raise SystemExit(f"{path} exists; choose another name")
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Identifier", "Channel", "DMX Universe", "DMX Channel"])
        for p in proposals:
            universe, _, channel = p["ma3_addr"].partition(".")
            writer.writerow([p["identifier"], p["fid"], universe if channel else "", int(channel) if channel else ""])


def print_report(report: dict, capture_source: str, ma3_source: str, positions_checked: bool) -> None:
    print(f"Capture: {capture_source}\ngrandMA3: {ma3_source}. "
          f"Positions {'checked' if positions_checked else 'not checked'}.")
    print(f"In sync: {len(report['in_sync'])} FIDs")
    labels = {"address_mismatch": "DMX address differs", "position_mismatch": "Position differs",
              "only_in_ma3": "Only in grandMA3", "only_in_capture": "Only in Capture",
              "duplicate_fid_in_capture": "Same FID on several Capture fixtures",
              "capture_patched_without_fid": "Patched in Capture but no Channel/FID",
              "ma3_unpatched": "In grandMA3 with no DMX address (groupings, unpatched), not compared",
              "proposals": "Proposed FID/patch for Capture fixtures without a Channel (matched by plan position)"}
    for key, label in labels.items():
        rows = report.get(key)
        if not rows:
            continue
        print(f"\n{label} ({len(rows)}):")
        for r in rows:
            print("  " + "  ".join(f"{k}={v}" for k, v in r.items()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = parser.add_mutually_exclusive_group()
    src.add_argument("--capture-live", action="store_true")
    src.add_argument("--capture", type=Path)
    ma3 = parser.add_mutually_exclusive_group()
    ma3.add_argument("--ma3-live", action="store_true")
    ma3.add_argument("--ma3-tsv", type=Path)
    ma3.add_argument("--ma3-json", type=Path)
    parser.add_argument("--osc-host", default="127.0.0.1")
    parser.add_argument("--osc-port", type=int, default=8000)
    parser.add_argument("--sdmx", default="1,2", help="universes announced for the live Capture read")
    parser.add_argument("--tol", type=float, default=0.05, help="position tolerance in metres")
    parser.add_argument("--match-distance", type=float, default=0.3, help="plan distance for proposals (m)")
    parser.add_argument("--proposals-csv", type=Path, help="write proposals as a build_import_csv.py changes file")
    parser.add_argument("--json", type=Path, help="also write the report as JSON")
    parser.add_argument("--print-ma3-probe", metavar="OUT_TSV", help="print the read-only Lua probe and exit")
    args = parser.parse_args()
    if args.print_ma3_probe:
        print(PROBE_LUA.format(out=args.print_ma3_probe))
        return 0
    if not (args.capture_live or args.capture) or not (args.ma3_live or args.ma3_tsv or args.ma3_json):
        parser.error("need a Capture source and a grandMA3 source")
    if args.capture_live:
        capture, capture_source = capture_live([int(u) for u in args.sdmx.split(",")])
    else:
        capture, capture_source = capture_from_file(args.capture)
    if args.ma3_json:
        ma3_fixtures, positions = read_ma3_json(args.ma3_json)
        ma3_source = str(args.ma3_json)
    else:
        tsv = run_ma3_probe(args.osc_host, args.osc_port) if args.ma3_live else args.ma3_tsv
        ma3_fixtures, positions = read_ma3_tsv(tsv)
        ma3_source = f"show open in onPC (probe {tsv})" if args.ma3_live else str(tsv)
    report = compare(capture, ma3_fixtures, positions, args.tol)
    report["proposals"] = propose_assignments(report, capture, ma3_fixtures, positions, args.match_distance)
    print_report(report, capture_source, ma3_source, bool(positions))
    if args.proposals_csv:
        write_proposals_csv(report["proposals"], args.proposals_csv)
        print(f"\nWrote {args.proposals_csv}")
    if args.json:
        args.json.write_text(json.dumps({"capture": capture_source, "ma3": ma3_source, **report},
                                        indent=1, ensure_ascii=False))
    differences = sum(len(v) for k, v in report.items() if k not in ("in_sync", "proposals", "ma3_unpatched"))
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main())
