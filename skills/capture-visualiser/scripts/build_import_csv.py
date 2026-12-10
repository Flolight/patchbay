#!/usr/bin/env python3
"""Build a short Capture "Import Fixture Data" CSV from an export plus the changes you want.

The output has only Fixture, Channel, DMX Universe, DMX Channel, Identifier, so an
import with "Identify fixtures by: Identifier" cannot move, rename or re-type anything.
Every patched fixture is written (unchanged ones keep their values); unpatched fixtures are
left out so the import cannot patch them. Line endings are CRLF, like Capture's export.

Changes come from one or both of:
  --changes FILE   CSV with an Identifier column and any of Channel, DMX Universe, DMX Channel
                   (an empty cell keeps the current value; write '-' to clear a Channel)
  --fid-by-address FILE
                   CSV with columns address,fid (address as U.C, e.g. 1.54). Sets Channel
                   for the fixture patched at that address. Two fixtures on one address is
                   an error: resolve them with --changes by Identifier.

Checks (exit 1 on failure, nothing written): unique Channel values, addresses inside
1..512 with the footprint, no DMX overlap inside a universe (footprint from the export's
"DMX Channels" column).

Usage:
  python3 build_import_csv.py --export export.csv [--changes c.csv] [--fid-by-address a.csv] \
      --out import.csv [--force]
"""
from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from capture_formats import parse_int, read_csv  # noqa: E402

COLUMNS = ["Fixture", "Channel", "DMX Universe", "DMX Channel", "Identifier"]
UNIVERSE_SIZE = 512


def load_changes(path: Path) -> dict[str, dict]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    if not rows or "Identifier" not in rows[0]:
        raise SystemExit(f"{path}: needs an Identifier column")
    return {r["Identifier"].strip(): r for r in rows if r["Identifier"].strip()}


def apply_fid_by_address(fixtures: list[dict], path: Path, protected: set[str]) -> list[str]:
    errors = []
    by_addr = defaultdict(list)
    for f in fixtures:
        if f["universe"] and f["address"]:
            by_addr[(f["universe"], f["address"])].append(f)
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            univ, _, chan = row["address"].strip().partition(".")
            key = (int(univ), int(chan))
            hits = [f for f in by_addr.get(key, []) if f["identifier"] not in protected]
            if len(hits) != 1:
                errors.append(f"address {row['address']}: {len(hits)} fixtures without an Identifier"
                              f" override (expected 1)")
                continue
            hits[0]["channel"] = int(row["fid"])
    return errors


def apply_changes(fixtures: list[dict], changes: dict[str, dict]) -> list[str]:
    by_id = {f["identifier"]: f for f in fixtures}
    errors = [f"Identifier not in export: {i}" for i in changes if i not in by_id]
    fields = {"Channel": "channel", "DMX Universe": "universe", "DMX Channel": "address"}
    for ident, row in changes.items():
        fixture = by_id.get(ident)
        if fixture is None:
            continue
        for column, key in fields.items():
            value = (row.get(column) or "").strip()
            if value == "-" and key == "channel":
                fixture[key] = None
            elif value:
                fixture[key] = parse_int(value)
    return errors


def check(fixtures: list[dict]) -> list[str]:
    errors = []
    seen = defaultdict(list)
    for f in fixtures:
        if f["channel"] is not None:
            seen[f["channel"]].append(f["fixture"])
    errors += [f"Channel {c} used {len(v)} times: {v}" for c, v in seen.items() if len(v) > 1]
    spans = defaultdict(list)
    for f in fixtures:
        if not (f["universe"] and f["address"]):
            continue
        end = f["address"] + (f["footprint"] or 1) - 1
        if f["address"] < 1 or end > UNIVERSE_SIZE:
            errors.append(f"{f['fixture']} {f['universe']}.{f['address']}: footprint ends at {end}")
        spans[f["universe"]].append((f["address"], end, f))
    for universe, items in spans.items():
        items.sort(key=lambda s: s[0])
        for (s1, e1, f1), (s2, e2, f2) in zip(items, items[1:]):
            if s2 <= e1:
                errors.append(f"DMX overlap in universe {universe}: {f1['fixture']} {s1}-{e1} "
                              f"(ch {f1['channel']}) and {f2['fixture']} {s2}-{e2} (ch {f2['channel']})")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--export", type=Path, required=True)
    parser.add_argument("--changes", type=Path)
    parser.add_argument("--fid-by-address", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--force", action="store_true", help="overwrite --out if it exists")
    args = parser.parse_args()
    if args.out.resolve() in {p.resolve() for p in (args.export, args.changes, args.fid_by_address) if p}:
        raise SystemExit("--out must not be one of the input files")
    if args.out.exists() and not args.force:
        raise SystemExit(f"{args.out} exists; pass --force to overwrite")

    fixtures = read_csv(args.export)
    before = {f["identifier"]: (f["channel"], f["universe"], f["address"]) for f in fixtures}
    changes = load_changes(args.changes) if args.changes else {}
    errors = []
    if args.fid_by_address:
        errors += apply_fid_by_address(fixtures, args.fid_by_address, set(changes))
    errors += apply_changes(fixtures, changes)
    errors += check(fixtures)
    if errors:
        print("NOT WRITTEN, fix these first:")
        print("\n".join(f"  - {e}" for e in errors))
        return 1

    # Unpatched fixtures are left out: on 10 Dec 2026 an import carrying rows with empty
    # DMX cells was followed by an MVR showing those fixtures at address 1 (was 0 before).
    written = [f for f in fixtures if f["universe"] and f["address"]]
    with args.out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\r\n")  # same as Capture's own export
        writer.writerow(COLUMNS)
        for f in written:
            writer.writerow([f["fixture"], f["channel"] or "", f["universe"], f["address"], f["identifier"]])
    changed = [f for f in fixtures if before[f["identifier"]] != (f["channel"], f["universe"], f["address"])]
    print(f"Wrote {args.out}: {len(written)} rows ({len(fixtures) - len(written)} unpatched left out), "
          f"{len(changed)} changed, checks passed.")
    for f in changed:
        old = before[f["identifier"]]
        print(f"  {f['fixture']}: ch {old[0]} -> {f['channel']}, addr {old[1]}.{old[2]} -> "
              f"{f['universe']}.{f['address']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
