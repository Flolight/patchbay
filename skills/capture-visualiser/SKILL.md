---
name: capture-visualiser
description: Read, check and edit lighting projects in the Capture visualiser (capture.se, Capture 2026) through its file exports and its CITP/CAEX network link, and compare them with a grandMA3 show. Use when asked to read a Capture project's fixtures, set channels/FIDs, DMX addresses or positions in Capture, select fixtures or grab the 3D view in Capture, build an Import Fixture Data CSV, export or check an MVR or glTF from Capture, compare Capture with an earlier MVR or with a grandMA3 patch and positions, or find which Capture menu does an export or import (English or French UI). Do NOT use to edit .c2p files directly (proprietary, never touch the bytes), for grandMA3-only show work, or for Vectorworks/WYSIWYG/Depence.
license: Private repository, all rights reserved.
compatibility: Capture 2026.1.x on macOS. Scripts need Python 3 standard library only; the MCP server runs with uv.
allowed-tools: Read, Write, Bash
---

# Capture visualiser

Capture has no scripting API. An agent works on a Capture project in three ways:

1. **Live** over CITP/CAEX, the agent acting as a console peer: read every fixture (with patch), change Channel, patch, unit, position and angles, select fixtures, grab the live view. No click needed.
2. **Read** the files a person exports (Fixture Data CSV, glTF, MVR). Needs one menu click each.
3. **Edit by file**: build a short CSV that the person imports with "Identify fixtures by: Identifier".

Agents cannot drive Capture's menu bar or the macOS save/open panels (Computer Use test, 10 Dec 2026), and AppleScript is blocked. Exports, imports and saves are clicks for the person: ask with the exact menu path from `references/formats-and-menus.md` section 2.

Never write to a `.c2p` file and never overwrite a person's export: work from copies, write outputs under new dated names. Live writes change the open project in memory; the person saves it.

## Live link (CITP/CAEX)

Needs Capture running with the project's console link on "(Automatic)" (Universes tab). Prefer the MCP tools below; the CLI does the same:

```bash
python3 scripts/caex_peer.py --sdmx 1,2 list --json out.json
python3 scripts/caex_peer.py --sdmx 1,2 modify --show-name NAME --identifier GUID --patch 2.220 --channel 2201 --dry-run
python3 scripts/caex_peer.py select GUID [GUID ...]
python3 scripts/caex_peer.py liveview /path/new.jpg
```

- `--sdmx 1,2` announces universes 1-2 (SDMX/UNam). Capture then reports and accepts the patch for them. No DMX levels are sent, so nothing goes dark (tested 10 Dec 2026). Without it every fixture reads Patched 0 / 1.1.
- **Write guards**: `--show-name` must equal the project open in Capture (no write to the wrong project); dry run by default, so show the plan and get a yes before writing; nothing reaches disk until the person saves in Capture; `revert` restores the before values. `CAPTURE_WRITE_ONLY` (fnmatch patterns) optionally limits which project names accept writes; unset by default.
- Every write reads back and returns `mismatches`; keep the returned plan, `revert_plan` / `capture_revert` restores the `before` values.
- Selection needs a console id per fixture; assigning one (FixtureIdentify) is a change to the project, so it is only done on writable projects.
- Live view needs one Capture view set to Live; otherwise it says so. A custom camera (position/focus in metres) or an MCP preset (`front`, `front_low`, `side_left`, `side_right`, `top`) renders from another angle without moving the user's view.
- **One CAEX peer at a time**: Capture links to a single console peer. While the MCP server holds the link, a second peer (the CLI) gets no answer, and the other way round. Use the MCP tools when the server runs.
- Unit, Circuit and Note can be written too (ChangedFields 0x02/0x08/0x10); setting a Channel also makes it the fixture's console id.

## MCP server

`scripts/capture_mcp.py` (stdio, `uv run --script`, mcp SDK 2.x). It keeps one CAEX connection open (about 0.6 s per call after the first) and passes real error messages to the client.

| Tool | Does |
|---|---|
| `capture_status` | Capture found, open project, writes allowed? |
| `capture_list_fixtures` | all fixtures with patch, Channel, position |
| `capture_modify_fixtures` | Channel, patch, unit, position, angles (dry-run default) |
| `capture_revert` | undo a modify plan |
| `capture_select_fixtures` | select in Capture so the person sees them |
| `capture_live_view` | JPEG of the live view |
| `capture_read_export`, `capture_verify_mvr`, `capture_build_import_csv` | file workflow below |
| `ma3_fixtures` | read-only probe of the show open in grandMA3 onPC: FID, patch, position |
| `capture_ma3_sync` | Capture vs grandMA3 report, with FID/patch proposals |

## Check Capture against grandMA3

```bash
python3 scripts/capture_ma3_sync.py --capture export.mvr --ma3-live --proposals-csv proposals.csv
```

- `--ma3-live` sends a read-only Lua probe (only `Get`, no `Cmd`) to the show **open** in onPC over OSC (127.0.0.1:8000) and reads FID, name, patch and position. `--ma3-tsv` reuses a probe file, `--ma3-json` takes `{"patch": [{"fid", "name", "address"}], "positions": {...}}` from any other source. Say which state each side came from.
- Reports address differences, fixtures on one side only, duplicate FIDs, patched-without-FID, position differences.
- **Proposals**: for each grandMA3 FID missing in Capture, the Capture fixture without a Channel at the same plan position (within 0.3 m, one-to-one). `--proposals-csv` writes them as a changes file for `build_import_csv.py --changes` or for `capture_modify_fixtures`. Tested 10 Dec 2026: the 8 EventPAR 2201-2208 matched at 0.0 m.
- Use an MVR for positions: CAEX and CSV positions use another reference point on the fixture (about 0.1 m in height).

## File workflow

1. Ask for File > Export Fixture Data > CSV (French: Fichier > Exporter les données...).
2. Write changes keyed by Identifier (`Identifier,Channel,DMX Universe,DMX Channel`; empty = keep, `-` clears a Channel), then:
   ```bash
   python3 scripts/build_import_csv.py --export export.csv --changes changes.csv --out import_YYYY-MM-DD.csv
   ```
   It refuses duplicate Channels, DMX overlaps and addresses past 512, and leaves unpatched rows out (Capture patches empty DMX cells at 1.1).
3. Person imports with "Identify fixtures by: Identifier", saves, exports MVR; then `python3 scripts/verify_mvr.py new.mvr --expect import.csv --previous older.mvr`.

Read any export with `python3 scripts/capture_read.py FILE [--json]`. CSV `Identifier` = glTF `identifier` = MVR `uuid` = CAEX CaptureInstanceId.

## Tests

`python3 -m unittest discover -s tests` runs offline against a fake Capture that reproduces the behaviour seen on Capture 2026.1.8 (EnterShow first, patch only on announced universes, FixtureIdentify before FixtureModify, big-endian GUIDs), plus the file readers and import checks. Run it after any change to the scripts.

## Gotchas

- An MVR re-imported with File > Import Model adds new objects; it does not update fixtures.
- With grandMA3, MVR `FixtureID` comes from Capture's Channel: fill Channel first or MA3 cannot match fixtures by FID.
- The probe needs onPC open, OSC input with Receive Command, and no dialog on screen.

## Files

- `references/formats-and-menus.md`: manual links, menu paths EN/FR, CSV schema, glTF/MVR mapping, OSC and CITP/CAEX/SDMX wire notes and test results.
- `scripts/caex_peer.py`: CITP/CAEX peer, CLI and library. `scripts/capture_mcp.py`: MCP server.
- `scripts/capture_ma3_sync.py`: Capture vs grandMA3 check and proposals (no dependency outside this folder).
- `scripts/capture_formats.py`, `capture_read.py`, `build_import_csv.py`, `verify_mvr.py`: file workflow.
- `tests/test_offline.py`: offline tests.
