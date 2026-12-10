---
name: grandma3-onpc
description: Read and change a grandMA3 onPC show from an agent on the same computer, with Lua files sent over OSC, a read-only fixture probe (FID, patch, 3D position), and proven show recipes. Use when asked to inspect a grandMA3 show (patch, groups, presets, cues, positions), run a Lua probe in onPC, compare the console with Capture or an MVR, or prepare a change to the open show. Do NOT use for Capture-only work (use capture-visualiser), for grandMA2, or to edit a show the user did not ask to change.
license: Private repository, all rights reserved.
compatibility: grandMA3 onPC 2.5.x on macOS. Scripts need Python 3 standard library only.
allowed-tools: Read, Write, Bash
---

# grandMA3 onPC

The agent drives onPC by writing a Lua file and sending `LuaFile "<path>"` to OSC `/cmd`. onPC runs it and the Lua writes its results to a `.txt` file next to it. Reads are safe. Anything that changes the show follows the rules below.

## Rules for show changes

- List every planned change in a table (item, what it holds, new name or action, side effect) and wait for the user's approval.
- Work on a new dated copy of the show (`<Show>_YYYY-MM-DD[letter]_gm3v2.5_mac.show`) and never overwrite an earlier file; name the full file when proposing it.
- Prefer structures the user can maintain by hand on the console (recipes, groups, presets) over agent-run scripts: on show day there may be no agent.
- Another session may be working on the open show: ask before loading a different show, and never save over someone else's work.

## Run a Lua file

```bash
python3 scripts/run_lua.py /path/probe.lua --wait 20
```

The Lua writes to the same path with `.txt` and ends with a line `DONE`. Exit 2 = onPC not listening on UDP 8000, 3 = timeout (usually a dialog open in onPC, which silently drops OSC commands). Setup: in onPC, Menu > In & Out > OSC, add an entry on interface 127.0.0.1, port 8000, with Receive and Receive Command on. Close any open dialog before sending: onPC ignores OSC commands while a popup is open.

## Read the fixtures (read-only)

The probe walks `Patch().Stages > Fixtures` recursively and writes `fid, POSX, POSY, POSZ, name, patch` per fixture, using only `Get` calls (no `Cmd`). Generate it with its output next to the Lua file, then run it:

```bash
D=$(mktemp -d)
python3 ../capture-visualiser/scripts/capture_ma3_sync.py --print-ma3-probe "$D/probe.txt" > "$D/probe.lua"
python3 scripts/run_lua.py "$D/probe.lua"
```

`capture_ma3_sync.py --ma3-live` and the Capture MCP tool `ma3_fixtures` do the same in one step. Positions are metres, MA3 axes (X right, Y upstage, Z up), the same as MVR. Tested 10 Dec 2026: 91 rows, positions equal to Capture's MVR within 0.1 mm.

## Read the patch without onPC

When onPC is closed or busy, export the patch as MVR from grandMA3 (or read the MVR the visualiser exported) and compare with `capture_ma3_sync.py --ma3-json`, which takes `{"patch": [{"fid", "name", "address"}], "positions": {...}}` from any source.

## Proven recipes

- **MVR into grandMA3**: Partial Show Read with "Use MVR Position/Rotation Columns" and "Merge MVR". Fill the visualiser's Channel first, so MVR FixtureID = FID and grandMA3 matches fixtures by FID.
- **Cues as recipes**: one recipe line = group + preset, so the operator can change a look by hand on the console without any script.
- **One shared colour preset** for a family used in every cue (e.g. face light): one Update of that preset changes the whole show.
- **Before a gig**: export the presets and sequences as XML and check them read-only; never run a script that stores into the show during the gig week without the operator's approval.

## gma3-mcp (evaluated, not installed)

[bdstark/gma3-mcp](https://github.com/bdstark/gma3-mcp) (MIT) is a full MCP server for onPC: patch, GDTF import, MVR import, 3D placement, groups, presets, recipes, cues, timecode, with read-back after each write. Checked 10 Dec 2026 at commit 9554b14: builds, 1,272 Node tests and the Lua tests pass offline; live-qualified on onPC 2.5.1.0 macOS (our tests ran on 2.5.1.1). It needs a Lua bridge plugin imported into the show (`Import Plugin Library ... At Plugin N`, listening on 127.0.0.1:9800, no auth, loopback only), so installing it changes the show: try it on a copy, with the user's approval, never during a show week. Until then, use the Lua-over-OSC route above.
