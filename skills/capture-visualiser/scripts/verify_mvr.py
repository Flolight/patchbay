#!/usr/bin/env python3
"""Check a Capture MVR export against the intended patch, and diff positions against an older MVR.

Matching is by Capture Identifier (= MVR Fixture uuid). Read-only.

  --expect FILE    the import CSV you fed Capture (or any Fixture Data CSV). Every row with a
                   Channel must appear in the MVR with FixtureID = Channel and the same first
                   DMX address.
  --previous FILE  an older MVR of the same project: lists fixtures added, removed, moved
                   (more than --tol metres) or re-patched.

Exit 1 if any --expect check fails. Position changes are reported, not failed.

Usage:
  python3 verify_mvr.py NEW.mvr [--expect import.csv] [--previous OLD.mvr] [--tol 0.01]
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from capture_formats import read_csv, read_mvr  # noqa: E402


def addr(f: dict) -> str:
    return f"{f['universe']}.{f['address']}" if f["address"] else "-"


def check_expected(mvr: dict[str, dict], expected: list[dict]) -> tuple[list[str], list[str]]:
    problems, warnings = [], []
    for e in expected:
        m = mvr.get(e["identifier"])
        if m is None:
            if e["channel"] or e["address"]:
                problems.append(f"missing in MVR: {e['fixture']} ch {e['channel']} {addr(e)}")
            continue
        if not e["address"] and not e["channel"]:
            if m["address"]:
                warnings.append(f"{e['fixture']}: unpatched in CSV but patched at {addr(m)} in the MVR "
                                f"(Capture writes 0 for unpatched; an import with empty DMX cells "
                                f"patches at 1.1, so unpatch it in Capture)")
            continue
        if e["channel"] != m["channel"]:
            problems.append(f"{e['fixture']} {addr(e)}: FixtureID {m['channel']} != expected {e['channel']}")
        if (e["universe"], e["address"]) != (m["universe"], m["address"]):
            problems.append(f"{e['fixture']} ch {e['channel']}: address {addr(m)} != expected {addr(e)}")
    return problems, warnings


def diff_previous(new: dict[str, dict], old: dict[str, dict], tol: float) -> list[str]:
    lines = [f"added: {new[i]['fixture']} ch {new[i]['channel']} {addr(new[i])}" for i in new if i not in old]
    lines += [f"removed: {old[i]['fixture']} ch {old[i]['channel']} {addr(old[i])}" for i in old if i not in new]
    for ident in new.keys() & old.keys():
        n, o = new[ident], old[ident]
        if n["pos_m"] and o["pos_m"]:
            dist = math.dist(n["pos_m"], o["pos_m"])
            if dist > tol:
                lines.append(f"moved {dist:.3f} m: {n['fixture']} ch {n['channel']} {o['pos_m']} -> {n['pos_m']}")
        if (n["channel"], addr(n)) != (o["channel"], addr(o)):
            lines.append(f"re-patched: {n['fixture']} ch {o['channel']} {addr(o)} -> ch {n['channel']} {addr(n)}")
    return sorted(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mvr", type=Path)
    parser.add_argument("--expect", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--tol", type=float, default=0.01, help="position tolerance in metres")
    args = parser.parse_args()
    new = {f["identifier"]: f for f in read_mvr(args.mvr)}
    with_fid = sum(1 for f in new.values() if f["channel"])
    print(f"{args.mvr.name}: {len(new)} fixtures, {with_fid} with FixtureID")
    status = 0
    if args.expect:
        problems, warnings = check_expected(new, read_csv(args.expect))
        print(f"\nAgainst {args.expect.name}: {'OK' if not problems else f'{len(problems)} problem(s)'}")
        print("\n".join(f"  - {p}" for p in problems))
        if warnings:
            print(f"Warnings ({len(warnings)}):")
            print("\n".join(f"  - {w}" for w in warnings))
        status = 1 if problems else 0
    if args.previous:
        old = {f["identifier"]: f for f in read_mvr(args.previous)}
        changes = diff_previous(new, old, args.tol)
        print(f"\nChanges since {args.previous.name}: {len(changes)}")
        print("\n".join(f"  - {c}" for c in changes))
    return status


if __name__ == "__main__":
    sys.exit(main())
