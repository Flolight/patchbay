#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=2.3,<3"]
# ///
"""MCP server for the Capture visualiser (capture.se), over CITP/CAEX plus Capture's export files,
with a Capture <-> grandMA3 sync check.

Run: uv run --script skills/capture-visualiser/scripts/capture_mcp.py   (stdio)

Writes go only to the project open in Capture (the caller names it), dry_run is on by default,
and every write returns a plan that capture_revert undoes. CAPTURE_WRITE_ONLY optionally limits names.
One CAEX connection is kept open between calls and reopened if Capture drops it.
"""
from __future__ import annotations

import csv
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import functools
import os

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import caex_peer  # noqa: E402
from capture_formats import read_any  # noqa: E402

SYNC_SCRIPT = HERE / "capture_ma3_sync.py"
SDMX = [1, 2]
__version__ = "0.1.0"

_server = MCPServer("capture", version=__version__)


class _Tools:
    """@mcp.tool() that turns expected failures into ToolError, whose message the client sees
    (mcp 2.x replaces any other exception with a bare 'Error executing tool')."""

    @staticmethod
    def tool():
        def wrap(fn):
            @functools.wraps(fn)
            def inner(*args, **kwargs):
                global _session
                try:
                    return fn(*args, **kwargs)
                except (caex_peer.CaptureError, RuntimeError, ValueError, OSError) as error:
                    if isinstance(error, OSError):
                        _session = None  # reconnect next time
                    raise ToolError(str(error)) from error
            return _server.tool()(inner)
        return wrap

    @staticmethod
    def run():
        _server.run()


mcp = _Tools()
_lock = threading.Lock()
_session: caex_peer.Session | None = None


def session() -> caex_peer.Session:
    """The shared CAEX session (with universes 1-2 announced, so patch data is visible)."""
    global _session
    with _lock:
        if _session is None or not _session.alive():
            _session = caex_peer.open_session(sdmx=SDMX)
        return _session


def _run(cmd: list[str], timeout: int = 300) -> dict:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return {"exit_code": proc.returncode, "output": proc.stdout.strip(), "errors": proc.stderr.strip()}


def _slim(f: dict) -> dict:
    return {"identifier": f["identifier"], "fixture": f"{f['manufacturer']} {f['fixture']}".strip(),
            "mode": f["mode"], "channel": f["channel"] or None, "unit": f["unit"],
            "patch": f"{f['universe']}.{f['address']}" if f["patched"] else None,
            "position_m": f["position"], "angles_deg": f["angles_deg"],
            "console_id": None if f["console_id"] == caex_peer.UNKNOWN_ID else f["console_id"]}


@mcp.tool()
def capture_status() -> dict:
    """Find Capture on the network (CITP on UDP 4809) and return the open project, and whether
    writes are allowed for it (always, unless CAPTURE_WRITE_ONLY is set and does not match)."""
    s = session()
    return {"capture": s.peer, "open_project": s.show_name,
            "writes_allowed": bool(s.show_name) and caex_peer.write_allowed(s.show_name)}


@mcp.tool()
def capture_list_fixtures() -> dict:
    """List every fixture of the project open in Capture: identifier (GUID), product, mode, Channel
    (= console FID), unit, DMX patch (universes 1-2), position (m; Capture axes X right, Y up,
    Z downstage) and angles. Read-only; fixtures are not dimmed."""
    data = caex_peer.read_fixtures(sdmx=SDMX, session=session())
    return {"project": data["show"], "count": len(data["fixtures"]), "fixtures": [_slim(f) for f in data["fixtures"]]}


@mcp.tool()
def capture_modify_fixtures(show_name: str, changes: list[dict], dry_run: bool = True) -> dict:
    """Change fixtures in the open Capture project, live. Default dry_run=True returns the plan only.

    show_name must equal the open project (see capture_status).
    changes: list of {"identifier": GUID, and any of "channel": int, "patch": "U.C" or "none",
    "unit": str, "circuit": str, "note": str, "position": [x, y, z] metres (Capture axes),
    "angles_deg": [x, y, z]}. Setting "channel" also makes it the fixture's console id.
    Show the plan to the user and get their agreement before calling with dry_run=False.
    After a real write, 'after' holds the values Capture reports and 'mismatches' lists anything
    that did not land. Keep the returned plan: capture_revert undoes it.
    """
    return caex_peer.modify_fixtures(show_name, changes, sdmx=SDMX, dry_run=dry_run, session=session())


@mcp.tool()
def capture_revert(show_name: str, plan: list[dict], dry_run: bool = True) -> dict:
    """Undo a capture_modify_fixtures write: restores each plan item's 'before' values for the fields
    it changed. Same guards as capture_modify_fixtures; dry_run=True by default."""
    return caex_peer.revert_plan(show_name, plan, sdmx=SDMX, dry_run=dry_run, session=session())


@mcp.tool()
def capture_select_fixtures(identifiers: list[str], show_name: str | None = None) -> dict:
    """Select fixtures in Capture (in that order) so the user sees which ones you mean; [] clears.
    Fixtures with no console id yet need one assigned first, which changes the project: that is
    only done when show_name is given and writable."""
    return caex_peer.select_fixtures(identifiers, show_name, session=session())


CAMERA_PRESETS = {  # Capture axes, metres: X right (cour), Y up, Z downstage (towards the audience)
    # Tuned on a ~16 m wide stage with a downstage catwalk: 'front' frames truss, stage and catwalk.
    "front": ([0, 7, 55], [0, 3, 2]),
    "front_low": ([0, 1.7, 30], [0, 2.5, 2]),
    "side_left": ([-40, 8, 6], [0, 3, 3]),
    "side_right": ([40, 8, 6], [0, 3, 3]),
    "top": ([0, 60, 6], [0, 0, 4]),
}


@mcp.tool()
def capture_live_view(out_path: str, width: int = 1280, height: int = 720, preset: str | None = None,
                      camera_position: list[float] | None = None, camera_focus: list[float] | None = None) -> dict:
    """Save a JPEG of Capture's first view in Live mode to out_path (never overwrites). Needs one view
    set to Live in Capture. Camera: the view's own camera by default, or a preset ('front', 'front_low',
    'side_left', 'side_right', 'top'), or explicit camera_position / camera_focus in metres (Capture axes:
    X right, Y up, Z downstage). The user's view does not move. Capture caps the size to the view's size.
    Then read the image to check a look or a focus."""
    if preset:
        if preset not in CAMERA_PRESETS:
            raise caex_peer.CaptureError(f"Unknown preset {preset!r}: {sorted(CAMERA_PRESETS)}")
        camera_position, camera_focus = CAMERA_PRESETS[preset]
    return caex_peer.live_view_image(Path(out_path).expanduser(), width, height, camera_position, camera_focus,
                                     session=session())


@mcp.tool()
def capture_read_export(path: str) -> dict:
    """Read a Capture export file (Fixture Data CSV/TSV, glTF/GLB with CAPTURE_model, or MVR) and
    return its fixtures with identifier, channel, DMX universe/address, footprint and position."""
    fixtures = read_any(Path(path).expanduser())
    return {"path": path, "count": len(fixtures), "fixtures": fixtures}


@mcp.tool()
def capture_build_import_csv(export_csv: str, changes: list[dict], out_path: str) -> dict:
    """Build a short CSV for Capture's File > Import Fixture Data (Identify fixtures by: Identifier).

    changes: list of {"Identifier": GUID, and any of "Channel", "DMX Universe", "DMX Channel"}
    (empty keeps the value, "-" clears a Channel). Refuses duplicate Channels, DMX overlaps and
    out-of-range addresses. Never overwrites out_path. The user then imports it in Capture.
    """
    with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="", encoding="utf-8") as tmp:
        writer = csv.DictWriter(tmp, fieldnames=["Identifier", "Channel", "DMX Universe", "DMX Channel"])
        writer.writeheader()
        for change in changes:
            writer.writerow({k: change.get(k, "") for k in writer.fieldnames})
    return _run([sys.executable, str(HERE / "build_import_csv.py"), "--export", export_csv,
                 "--changes", tmp.name, "--out", out_path])


@mcp.tool()
def capture_verify_mvr(mvr: str, expect_csv: str | None = None, previous_mvr: str | None = None) -> dict:
    """Check a Capture MVR export: FixtureID and first address against an import CSV (expect_csv),
    and fixtures added, removed, moved or re-patched since an older MVR (previous_mvr)."""
    cmd = [sys.executable, str(HERE / "verify_mvr.py"), mvr]
    if expect_csv:
        cmd += ["--expect", expect_csv]
    if previous_mvr:
        cmd += ["--previous", previous_mvr]
    return _run(cmd)


@mcp.tool()
def ma3_fixtures(osc_port: int = 8000) -> dict:
    """Read every fixture's FID, name, DMX patch and position (m, grandMA3 axes) from the show OPEN in
    grandMA3 onPC, with a read-only Lua probe sent over OSC (only Get calls, no commands). Needs
    onPC's OSC input with 'Receive Command' and no dialog open."""
    sys.path.insert(0, str(HERE))
    import capture_ma3_sync
    path = capture_ma3_sync.run_ma3_probe(osc_port=osc_port)
    fixtures, positions = capture_ma3_sync.read_ma3_tsv(path)
    return {"tsv": str(path), "count": len(fixtures),
            "fixtures": [{**f, "position_m": positions.get(f["fid"])} for f in fixtures]}


@mcp.tool()
def capture_ma3_sync(capture_file: str | None = None, ma3_tsv: str | None = None, ma3_json: str | None = None,
                     proposals_csv: str | None = None, tolerance_m: float = 0.05) -> dict:
    """Compare Capture with grandMA3 by FID: DMX address differences, fixtures only on one side,
    duplicate FIDs, position differences, and FID/patch proposals for Capture fixtures without a
    Channel that sit where a missing grandMA3 FID is.

    capture_file: a Capture CSV/glTF/MVR export (MVR is best for positions); without it Capture is
    read live. grandMA3: by default the read-only probe runs in the show open in onPC; or give a
    probe TSV (ma3_tsv) or a patch JSON (ma3_json). proposals_csv writes the proposals as a changes
    file for capture_build_import_csv or capture_modify_fixtures. Read-only on both sides.
    """
    cmd = [sys.executable, str(SYNC_SCRIPT), "--tol", str(tolerance_m)]
    cmd += ["--capture", capture_file] if capture_file else ["--capture-live"]
    if ma3_json:
        cmd += ["--ma3-json", ma3_json]
    elif ma3_tsv:
        cmd += ["--ma3-tsv", ma3_tsv]
    else:
        cmd += ["--ma3-live"]
    if proposals_csv:
        cmd += ["--proposals-csv", proposals_csv]
    return _run(cmd)


if __name__ == "__main__":
    mcp.run()
