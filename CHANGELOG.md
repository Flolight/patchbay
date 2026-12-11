# Changelog

## 0.1.0 - 2026-12-11

First release.

- **capture-visualiser skill**: live link to Capture over CITP/CAEX (read fixtures, change Channel, patch, unit, circuit, note, position and angles, select fixtures, live view with camera presets), readers for Fixture Data CSV, glTF and MVR exports, an import CSV builder, an MVR checker and a Capture to grandMA3 sync check.
- **Capture MCP server** with 11 tools. Writes are a dry run by default, read back after applying, and can be reverted.
- **grandma3-onpc skill**: runs Lua in onPC over OSC, with a read-only fixture probe.
- Offline tests for both skills, run in CI on macOS and Linux with Python 3.11 to 3.13.
