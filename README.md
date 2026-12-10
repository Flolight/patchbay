# lighting-agent-tools

Agent skills and an MCP server that let a coding agent (Kiro, Claude Code or any MCP client) work on a lighting show across the **Capture** visualiser and **grandMA3 onPC**.

| Folder | What it does |
|---|---|
| `skills/capture-visualiser/` | Reads and edits a Capture project live over CITP/CAEX (fixtures, Channel, patch, position, live 3D view), reads Capture exports (Fixture Data CSV, glTF, MVR), builds safe import CSVs, verifies MVRs, compares Capture with grandMA3. Includes the MCP server `scripts/capture_mcp.py`. |
| `skills/grandma3-onpc/` | Runs Lua in grandMA3 onPC over OSC, with a read-only fixture probe (FID, patch, position) and rules for changing a show safely. |

Tested with Capture 2026.1.8 and grandMA3 onPC 2.5.1.1 on macOS.

## Install

1. Copy or symlink each folder of `skills/` into your agent's skills folder (Kiro: `~/.kiro/skills/`, Claude Code: `~/.claude/skills/`).
2. Add the MCP server (needs [uv](https://docs.astral.sh/uv/)):
   ```json
   "capture": {
     "command": "uv",
     "args": ["run", "--quiet", "--script", "/path/to/skills/capture-visualiser/scripts/capture_mcp.py"]
   }
   ```
3. In Capture, keep the project's console link on **(Automatic)** (Universes tab). In grandMA3 onPC, enable OSC input on 127.0.0.1:8000 with "Receive Command".

## Safety

- Writes to Capture go only to the project open in Capture, which the caller must name. Every write is a dry run by default, is read back, and returns a plan that `capture_revert` undoes. Nothing reaches disk until you save in Capture. `CAPTURE_WRITE_ONLY` (fnmatch patterns) can further restrict which project names accept writes.
- The grandMA3 probe only reads (`Get` calls, no commands).
- Capture accepts one CAEX console peer at a time.

## Tests

```bash
python3 -m unittest discover -s skills/capture-visualiser/tests
```

The tests run offline against a fake Capture that reproduces the behaviour observed on Capture 2026.1.8.

## Notes

Not affiliated with Capture Sweden or MA Lighting. Capture and grandMA3 are trademarks of their owners. Protocol references: [CITP/CAEX](https://www.capture.se/Support/Developers), [CAPTURE_model](https://www.capture.se/Portals/0/Downloads/CAPTURE_model.md), [MVR](https://github.com/mvrdevelopment/spec).
