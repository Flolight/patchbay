# 💡 patchbay

[![tests](https://github.com/Flolight/patchbay/actions/workflows/tests.yml/badge.svg)](https://github.com/Flolight/patchbay/actions/workflows/tests.yml) ![version](https://img.shields.io/badge/version-0.1.0-blue) ![license](https://img.shields.io/badge/license-MIT-green)

**Let a coding agent work on your lighting show in the Capture visualiser and grandMA3 onPC.**

Two agent skills and one MCP server. With them, an agent such as Kiro, Claude Code or any other MCP client can read the rig, fix Channel IDs and patch, move fixtures, check that Capture and the console agree, and grab a picture of the 3D view. Every change to Capture is shown as a plan before it is applied, and it can be reverted.

```mermaid
flowchart LR
    A["🤖 Agent<br/>(Kiro, Claude Code...)"] -- MCP --> M["capture_mcp.py"]
    M -- "CITP / CAEX<br/>(UDP 4809 + TCP)" --> C["🎥 Capture"]
    M -- "OSC → Lua<br/>(UDP 8000, read-only)" --> G["🎛️ grandMA3 onPC"]
    A -. "reads exports<br/>CSV · glTF · MVR" .-> F["📁 Files"]
```

---

## ✨ What you can ask the agent

- *"List every fixture in Capture with its Channel, patch and position."*
- *"Give the 8 Event Pars FIDs 2201 to 2208 and patch them at 2.220."* The agent shows the plan, waits for your yes, writes it, then reads it back.
- *"Do Capture and the console agree?"* It compares FIDs, patch and 3D positions, then proposes fixes for the mismatches.
- *"Show me the rig from the front."* It returns a JPEG of the live view, from a camera preset, without moving your own view.
- *"Is this MVR export complete compared with last week's?"*
- *"Build an Import Fixture Data CSV that only sets the FIDs."*

## 🧰 What's inside

| Path | What it does |
|---|---|
| [`skills/capture-visualiser/`](skills/capture-visualiser/SKILL.md) | Live link to Capture over CITP/CAEX, readers for Capture's exports, an import CSV builder, an MVR checker, and the Capture ↔ grandMA3 sync check |
| [`skills/grandma3-onpc/`](skills/grandma3-onpc/SKILL.md) | Runs Lua in onPC over OSC, includes a read-only fixture probe (FID, patch, position), and sets rules for changing a show safely |
| [`scripts/capture_mcp.py`](skills/capture-visualiser/scripts/capture_mcp.py) | The MCP server (11 tools, listed below) |

### MCP tools

| Tool | Does |
|---|---|
| `capture_status` | Checks the link and returns the open project's name |
| `capture_list_fixtures` | Lists every fixture with Channel, patch, position and angles |
| `capture_modify_fixtures` | Changes Channel, patch, unit, circuit, note, position or angles (dry run by default) |
| `capture_revert` | Undoes a plan returned by a modify call |
| `capture_select_fixtures` | Selects fixtures in Capture |
| `capture_live_view` | Saves a JPEG of the live view (presets: `front`, `front_low`, `side_left`, `side_right`, `top`) |
| `capture_read_export` | Reads a Fixture Data CSV, a glTF or an MVR |
| `capture_build_import_csv` | Writes an import CSV that changes only the listed fields |
| `capture_verify_mvr` | Checks an MVR against the expected values or a previous MVR |
| `ma3_fixtures` | Reads FIDs, patch and positions from onPC (read-only) |
| `capture_ma3_sync` | Compares Capture with grandMA3 and proposes fixes |

The scripts also run from the command line: `caex_peer.py`, `capture_read.py`, `build_import_csv.py`, `verify_mvr.py`, `capture_ma3_sync.py` and `run_lua.py` all take `--help`.

---

## 🚀 Install

**Requirements:** Python 3.11+, and [uv](https://docs.astral.sh/uv/) for the MCP server. The scripts use only the Python standard library.

1. **Clone the repo and link the skills** into your agent's skills folder:
   ```bash
   git clone https://github.com/Flolight/patchbay.git
   cd patchbay
   ln -s "$PWD/skills/capture-visualiser" ~/.kiro/skills/     # Kiro
   ln -s "$PWD/skills/grandma3-onpc"      ~/.kiro/skills/
   # Claude Code: use ~/.claude/skills/ instead
   ```
2. **Add the MCP server** to your client's MCP config:
   ```json
   {
     "mcpServers": {
       "capture": {
         "command": "uv",
         "args": ["run", "--quiet", "--script", "/absolute/path/to/patchbay/skills/capture-visualiser/scripts/capture_mcp.py"]
       }
     }
   }
   ```
3. **In Capture**, set the project's console link to **(Automatic)** in the Universes tab.
4. **In grandMA3 onPC**, add an OSC entry on interface 127.0.0.1, port 8000, with *Receive* and *Receive Command* turned on.

Then ask the agent: *"capture status"*.

## 🛡️ Safety

| Guard | How it works |
|---|---|
| Right project only | Every write names the project, and the name must match the project open in Capture |
| Dry run first | Writes return a plan and change nothing until `dry_run=false` |
| Read-back | After a write, the tool reads the values back and reports any `mismatches` |
| Undo | Each plan keeps the previous values, and `capture_revert` restores them |
| Nothing saved for you | Changes stay in Capture's memory until you save the project yourself |
| Console untouched | The grandMA3 probe only uses `Get` calls and sends no commands to the show |
| Optional allow-list | `CAPTURE_WRITE_ONLY` (fnmatch patterns) limits which project names accept writes |

The tools never edit `.c2p` files. Exports and imports stay as clicks for you, and the skill tells the agent which menu to ask for, in the English or French UI.

## ⚠️ Good to know

- **Capture accepts one console peer at a time.** While the MCP server holds the link, the command-line tool gets no answer, and the other way round.
- **Patch needs universes announced.** The tools announce the universes (SDMX/UNam) so that Capture reports the patch and accepts patch changes. They send no DMX levels, so nothing goes dark.
- **Live view** needs one Capture view set to *Live*. The image size is capped at the size of that view.
- **Use it on a trusted show network only.** CITP/CAEX has no authentication: any machine on the network that can reach Capture can change the project, and finding Capture means listening on UDP 4809 on every interface, because CITP discovery uses multicast. The grandMA3 OSC input on 127.0.0.1 is reachable only from the same computer.
- **macOS is the tested platform.** The offline tests also run on Linux in CI. Capture and onPC exist on Windows, but these tools have not been tried there yet: feedback welcome.

## 🧪 Tests

```bash
python3 -m unittest discover -s skills/capture-visualiser/tests -v
python3 -m unittest discover -s skills/grandma3-onpc/tests -v
```

The tests run offline: the Capture tests against a fake Capture that reproduces what we observed on the real one, the grandMA3 tests against a fake onPC that answers OSC. [CI](.github/workflows/tests.yml) runs them on macOS and Linux with Python 3.11 to 3.13, and checks that the MCP server starts. Changes are listed in the [CHANGELOG](CHANGELOG.md).

**Tested with:** Capture 2026.1.8 and grandMA3 onPC 2.5.1.1 on macOS.

## 📚 References

- [CITP / CAEX developer documentation](https://www.capture.se/Support/Developers) (Capture)
- [CAPTURE_model](https://www.capture.se/Portals/0/Downloads/CAPTURE_model.md)
- [MVR specification](https://github.com/mvrdevelopment/spec)
- [grandMA3 Lua and OSC](https://help.malighting.com/)
- [bdstark/gma3-mcp](https://github.com/bdstark/gma3-mcp): a full MCP server for onPC, evaluated in the grandMA3 skill

---

## ⚖️ License and trademarks

- Code and docs: [MIT](LICENSE).
- **Not affiliated with, endorsed or supported by Capture Sweden AB or MA Lighting Technology GmbH.** Capture is a trademark of Capture Sweden AB; MA Lighting, grandMA3 and onPC are trademarks of MA Lighting Technology GmbH. The names are used only to say what these tools work with.
- These tools contain no code, binaries or files from Capture or grandMA3. They talk to them only through documented interfaces: CITP/CAEX and the CAPTURE_model glTF extension, which Capture Sweden publishes for third-party integration, and the OSC input and Lua plugin API built into grandMA3. They never read or write Capture's `.c2p` project files or grandMA3 `.show` files.
- You need your own licensed copy of Capture and grandMA3 onPC, used under their own licence terms.
