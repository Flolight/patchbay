# Capture formats, menus and network surfaces

Contents
1. Manual and sources
2. Menu paths (English / French UI)
3. Fixture Data CSV schema
4. glTF CAPTURE_model
5. MVR as written by Capture 2026.1.8
6. Network: OSC 4004 and CITP/CAEX

## 1. Manual and sources

- Reference manual, one HTML page per chapter, fetchable as plain text: [File Menu](https://www.capture.se/Manual/en-UK/2026/FileMenu.html), [Appendix (protocols, OSC, licensing CLI)](https://www.capture.se/Manual/en-UK/2026/Appendix.html), [Universes Tab](https://www.capture.se/Manual/en-UK/2026/UniversesTab.html). `index.html` returns 404. Offline EPUB from the [Documentation page](https://www.capture.se/Support/Documentation).
- [Developers page](https://www.capture.se/Support/Developers): CITP, [CAEX spec F (PDF)](https://www.capture.se/Portals/0/Downloads/CITP%20CAEX%20Specification%20F.pdf), [CAPTURE_model.md](https://www.capture.se/Portals/0/Downloads/CAPTURE_model.md).
- Base CITP header and PINF layout, as implemented: [hossimo/CITP-Dissector](https://github.com/hossimo/CITP-Dissector) (`citp.lua`).
- UI strings for any language: `/Applications/Capture 2026.app/Contents/Resources/Languages/<Lang>.c2l` (UTF-8 text, `Phrase <Key> <label>`). Grep it to translate a menu name.
- No scripting API, no AppleScript dictionary, no headless export/import. CLI flags exist only for licensing (`-installKeyFile`, `-uninstallKeyFile`).

## 2. Menu paths

| Task | English | French UI |
|---|---|---|
| Export fixture list (CSV/TSV, Lightwright, grandMA2 XML, Hog 4) | File > Export Fixture Data... | Fichier > Exporter les données... |
| Import fixture list | File > Import Fixture Data... | Fichier > Importer les données... |
| Key for import | dialog field "Identify fixtures by:" > Identifier | "Identifier par :" > Identifier |
| Export MVR 1.4 / glTF / GLB / DXF | File > Export Model... | Fichier > Exporter un modèle... |
| Import MVR, glTF, 3ds, DWG... (adds objects in parallel, drag in) | File > Import Model... | Fichier > Importer un fichier... |
| Save for an older Capture version only | File > Export Project... | Fichier > Exporter un projet... |
| Console link per project | Universes tab > "Project console link:" (Automatic / Disabled) | onglet Univers > "Lien vers la console" |
| Global auto link | Preferences > Connectivity > Automatic Console Link | |

Export dialog used on 10 Dec 2026 (French UI): Filter off, "Sélection des objets" unchecked, coordinate system "X cour, Y hauteur, Z face", metres. Re-import with the same coordinate system when position columns are present.

Import Model of an MVR does **not** merge into existing fixtures: it adds new objects and asks you to map fixture types. Use Fixture Data import for edits.

## 3. Fixture Data CSV schema

Capture 2026.1.8, File > Export Fixture Data > CSV: UTF-8, **CRLF**, comma separator, values with a decimal comma are quoted (`"-2,25m"`), lengths carry a unit suffix (`m`), angles a `°`, weight `kg`. 45 columns, in this order:

```
Fixture,Optics,Wattage,Unit,Circuit,Channel,Groups,DMX Universe,DMX Channel,DMX Mode,DMX Channels,
DMX Universe #2,DMX Channel #2,DMX Mode #2,DMX Channels #2,P3 Fixture Number,Layer,Focus,Filters,
Gobos,Accessories,Purpose,Note,Weight,Location,Position X,Position Y,Position Z,Rotation X,
Rotation Y,Rotation Z,Focus Pan,Focus Tilt,Invert Pan,Pan Range,Pan Start Limit,Pan End Limit,
Invert Tilt,Tilt Range,Tilt Start Limit,Tilt End Limit,Zoom,Framing Shutters,Identifier,External Identifier
```

- `Channel` = console channel / grandMA3 FID. `DMX Channels` = footprint of the mode. `Identifier` = Capture GUID (same as glTF identifier and MVR uuid).
- Unpatched fixtures have empty `DMX Universe` / `DMX Channel`.
- Proven import (10 Dec 2026): a 5-column file `Fixture,Channel,DMX Universe,DMX Channel,Identifier`, CRLF, "Identify fixtures by" = Identifier. It set the FID on 44 fixtures and moved 3 addresses, nothing else. **Never put rows with empty DMX Universe / DMX Channel in an import file: Capture patches them at 1.1.** Evidence: Capture writes `Address 0` in MVR for an unpatched fixture (the fan in the 8 Dec MVR; MVR addresses are 1-based, so 0 is the only "unpatched" value). The 13:05 CSV export had 17 unpatched fixtures. The import at about 13:20 carried them with empty DMX cells, and the 13:34 MVR shows all 17 at address 1 and no 0 left. Mechanism inferred (empty cell read as 1); confirm in the Fixtures tab, where their Patch should read 1.1 instead of "non connecté" / "Unpatched". Fix in Capture: select them, right-click > Unpatch (French "Dé-patcher"). `build_import_csv.py` leaves unpatched rows out.

## 4. glTF CAPTURE_model

File > Export Model > glTF (.gltf JSON or .glb). Each node may carry `extensions.CAPTURE_model` with `identifier` and, for fixtures, `fixture`: `manufacturer`, `name`, `atlabase_identifier`, `is_dimmer`, `channel`, `circuit`, `note`, `filters[]`, `gobos[]`, `patch[]` (`name`, `channel_count`, `universe` and `channel`, both 1-based). Fixture nodes can nest (scroller on a conventional). Position = composed node matrices, glTF is Y-up in metres. This is the richest read format (filters, gobos, all patch points).

## 5. MVR as written by Capture 2026.1.8

`GeneralSceneDescription.xml`, MVR 1.4. Per fixture: `uuid` = Identifier, `name` = product, `Matrix` in mm (`{u}{v}{w}{offset}`), `FixtureID` = Channel (0 when empty), `UnitNumber` = Unit, `Addresses/Address break="0"` = **absolute** first address ((universe-1)*512+channel), GDTF spec and mode. No materials, no extra patch points, no filters. Axes differ from the CSV export's chosen system: compare positions MVR-to-MVR, not MVR-to-CSV.

## 6. Network

- **OSC** TCP/UDP 4004: `/ping`, `/getCatalogs`, `/catalog/...`, `/view/{0-2|live}/<property>`, `/view/live/getStatus`, `/view/{i}/position`. No fixture methods.
- **CITP discovery**: Capture multicasts PINF/PLoc on UDP 4809 to 224.0.0.180 ("Legacy (Recommended)") roughly every second, type `Visualizer`, name `Capture @ <host> (<ip>)`, with its TCP listening port (57904 on 10 Dec 2026; read it from the PLoc, it may change per launch).
- **CITP header** (20 bytes, little-endian): `CITP` cookie, version 1.0, uint16 RequestIndex, uint32 MessageSize (whole message), uint16 PartCount, uint16 Part, 4-char ContentType (`PINF`, `CAEX`, `SDMX`, `MSEX`). CAEX then has a numeric uint32 ContentCode. Strings: PINF uses null-terminated ASCII, CAEX `ucs2` = null-terminated UTF-16LE. guid = Microsoft mixed-endian.
- **CAEX Show Synchronization** codes: EnterShow 0x00020100, LeaveShow 0x00020101, SetFixtureTransformationSpace 0x00020150, FixtureListRequest 0x00020200, FixtureList 0x00020201, FixtureModify 0x00020202, FixtureRemove 0x00020203, FixtureIdentify 0x00020204, FixtureSelection 0x00020300, FixtureConsoleStatus 0x00020400, NACK 0xFFFFFFFF. Live view: GetLiveViewStatus 0x100, GetLiveViewImage 0x200 (JPEG). Universe and channel in FixtureList are 0-based. Coordinates right-handed, Y up, Z downstage, angles radians X-Y-Z.
- **Tested 10 Dec 2026 (Capture 2026.1.8, `scripts/caex_peer.py list`)**, no click needed with the project console link on "(Automatic)":
  1. Connect TCP to the port from Capture's PLoc. Capture sends PINF/PNam, SDMX/Capa, CAEX GetLaserFeedList and EnterShow (project name, without `.c2p`).
  2. A FixtureListRequest alone gets **no answer**. Send PINF/PNam on TCP, multicast our own PLoc (`LightingConsole`), then send **EnterShow**: Capture answers with its own FixtureListRequest (the script NACKs it, Reason 3) and sends FixtureList Type 0 with every fixture.
  3. Fields seen: CaptureInstanceId, product, mode, Channel, Unit, position (m, Y up, Z downstage), angles. `console_id` = 0xffffffff and Patched = 0 / 1.1 for every fixture: the patch is reported only for universes the peer controls.
  4. **CaptureInstanceId bytes are plain big-endian (`uuid.UUID(bytes=...)`), not the COM mixed-endian the spec states.** Decoded that way they equal the CSV Identifier and MVR uuid (61/61).
  5. The project file on disk did not change (same SHA-1 and mtime before and after).
- **Write tested 10 Dec 2026 on a throwaway copy** (`caex_peer.py modify`): FixtureIdentify (GUID big-endian, console id 7001) then FixtureModify with ChangedFields 0x04 (Channel) set an Event Par's Channel from 0 to 7001. Capture sent no NACK. A read-back showed `console_id 0x1b59` and Channel 7001. The console id stays on the fixture in that project. Position/angles (0x20) also tested on the same fixture: x moved from -1.0625 to -0.5625 m and Z rotation set to 30°, both read back over CAEX (X -180° reads back as +π, the same angle). **Patch needs the peer to be a DMX source.** Without SDMX, a patch FixtureModify (0x01) is accepted with no NACK but not applied (Fixtures tab still "non connecté", 10 Dec 15:08), and FixtureList reports Patched 0 / 1.1 for every fixture. With `--sdmx 1,2` the peer sends SDMX/Capa (0 capabilities), SDMX/UNam for each universe (uint8 0-based index + null-terminated name) and SDMX/ChBk every 0.5 s (uint8 blind=0, uint8 index, uint16 first=0, uint16 count=512, 512 zero bytes). Then (tested 10 Dec 15:20 on the throwaway copy):
  - FixtureList reports the real patch (44 of 61 patched, correct addresses);
  - patch to 1.90 is applied and read back (`1.90 True`), and `--patch none` unpatches (read back `False`).
  Later the same day: **UNam alone is enough**. Without any ChBk, FixtureList still reports the patch (45 patched), and a patch write (1.90 to 1.100) plus revert applied and read back. `caex_peer.py` therefore sends no levels by default, so fixtures do not go dark. With levels (`sdmx_levels=True`), Capture takes these universes from the peer at zero.
- FixtureSelection (console ids) was accepted with no NACK. GetLiveViewStatus answered `available: False` while no view was in Live mode. Layout of the SDMX messages: [Wireshark packet-citp.c](https://gitlab.com/wireshark/wireshark/-/blob/master/epan/dissectors/packet-citp.c). `modify` starts from Capture's current values, so the fields you do not change are sent unchanged.
- Capture's console link: only one advanced link at a time (Art-Net, sACN, CITP, Eos, MA-Net3...). FixtureModify, FixtureRemove and FixtureList Type 1/2 change the open project: never send them to a show project, only to a throwaway copy with the user's agreement.
