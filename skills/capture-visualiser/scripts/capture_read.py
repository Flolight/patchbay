#!/usr/bin/env python3
"""Print the fixtures of a Capture export (Fixture Data CSV/TSV, glTF/GLB or MVR).

Read-only. Usage:
  python3 capture_read.py FILE [--json] [--patched-only]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from capture_formats import read_any  # noqa: E402


def fmt_addr(f: dict) -> str:
    return f"{f['universe']}.{f['address']}" if f["universe"] and f["address"] else "-"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    parser.add_argument("--patched-only", action="store_true", help="skip fixtures with no DMX address")
    args = parser.parse_args()
    fixtures = read_any(args.file)
    if args.patched_only:
        fixtures = [f for f in fixtures if f["address"]]
    if args.json:
        print(json.dumps(fixtures, indent=1, ensure_ascii=False))
        return 0
    patched = sum(1 for f in fixtures if f["address"])
    with_channel = sum(1 for f in fixtures if f["channel"])
    print(f"{args.file.name}: {len(fixtures)} fixtures, {patched} patched, {with_channel} with a Channel/FID")
    print("channel\taddr\tfoot\tfixture\tlayer\tpos_m\tidentifier")
    for f in sorted(fixtures, key=lambda f: (f["channel"] is None, f["channel"] or 0, fmt_addr(f))):
        print(f"{f['channel'] or '-'}\t{fmt_addr(f)}\t{f['footprint'] or '-'}\t{f['fixture']}\t"
              f"{f['layer'] or '-'}\t{f['pos_m']}\t{f['identifier']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
