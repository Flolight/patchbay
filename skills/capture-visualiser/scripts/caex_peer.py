#!/usr/bin/env python3
"""CITP/CAEX peer for Capture: read its fixture list live, change, select and revert fixtures,
and grab the live 3D view.

Capture multicasts PINF/PLoc ("Visualizer", with its TCP port) on UDP 4809. This module
connects over TCP as a "LightingConsole" peer, sends PNam/PLoc and EnterShow, and Capture
then answers FixtureListRequest with its full FixtureList.

Patch data: Capture reports and accepts patch changes only on universes the peer has
announced (CITP/SDMX UNam). Announcing is enough (tested 10 Dec 2026); levels (ChBk) are
only sent with sdmx_levels=True, which makes those universes show at zero in Capture.

Capture's own FixtureListRequest is answered with a NACK (refused), so Capture never
receives a console patch it could reconcile against.

CLI:
  python3 caex_peer.py discover
  python3 caex_peer.py [--sdmx 1,2] list [--json out.json]
  python3 caex_peer.py [--sdmx 1,2] modify --show-name NAME --identifier GUID
        [--channel N] [--patch U.C|none] [--unit U] [--position x,y,z] [--angles-deg x,y,z] [--dry-run]
  python3 caex_peer.py select GUID [GUID ...]
  python3 caex_peer.py liveview OUT.jpg [--width 1280 --height 720]
Writes are refused unless NAME is the project open in Capture. Optional extra filter:
CAPTURE_WRITE_ONLY (comma-separated fnmatch patterns), unset by default.
CAPTURE_HOST / CAPTURE_PORT skip multicast discovery (used by the offline tests).

Library: open_session, read_fixtures, modify_fixtures, revert_plan, select_fixtures,
live_view_status, live_view_image. Every call accepts session= to reuse a connection.
Wire format: references/formats-and-menus.md section 6, CAEX spec F, Wireshark packet-citp.c.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import math
import os
import socket
import struct
import sys
import threading
import time
import uuid
from pathlib import Path

CITP_PORT = 4809
CITP_GROUPS = ("224.0.0.180", "239.224.0.180")
HEADER = struct.Struct("<4sBBHIHH4s")  # cookie, major, minor, req index, size, part count, part, type
CAEX_NAMES = {
    0x00000100: "GetLiveViewStatus", 0x00000101: "LiveViewStatus", 0x00000200: "GetLiveViewImage",
    0x00000201: "LiveViewImage", 0x00010100: "SetCueRecordingCapabilities", 0x00010200: "RecordCue",
    0x00010300: "SetRecorderClearingCapabilities", 0x00010400: "ClearRecorder",
    0x00020100: "EnterShow", 0x00020101: "LeaveShow", 0x00020150: "SetFixtureTransformationSpace",
    0x00020200: "FixtureListRequest", 0x00020201: "FixtureList", 0x00020202: "FixtureModify",
    0x00020203: "FixtureRemove", 0x00020204: "FixtureIdentify", 0x00020300: "FixtureSelection",
    0x00020400: "FixtureConsoleStatus", 0x00030100: "GetLaserFeedList", 0xFFFFFFFF: "NACK",
}
CODE = {v: k for k, v in CAEX_NAMES.items()}
ID_TYPES = {0x05: "RDMManufacturerId", 0x00: "RDMDeviceModelId", 0x01: "RDMPersonalityId",
            0x02: "AtlaBaseFixtureId", 0x03: "AtlaBaseModeId", 0x04: "CaptureInstanceId"}
UNKNOWN_ID = 0xFFFFFFFF
PEER_NAME = "Kiro CAEX peer"
NACK_REASONS = {0: "unknown request", 1: "malformed", 2: "internal error", 3: "refused"}


class CaptureError(RuntimeError):
    """Capture not found, wrong project, refused write or protocol problem."""


# ---------- encoding helpers ----------
def citp(content_type: bytes, body: bytes, request_index: int = 0) -> bytes:
    return HEADER.pack(b"CITP", 1, 0, request_index, HEADER.size + len(body), 1, 0, content_type) + body


def caex(code: int, payload: bytes = b"", request_index: int = 0) -> bytes:
    return citp(b"CAEX", struct.pack("<I", code) + payload, request_index)


def ascii_z(text: str) -> bytes:
    return text.encode("ascii") + b"\0"


def ucs2_z(text: str) -> bytes:
    return text.encode("utf-16-le") + b"\0\0"


def ploc(tcp_port: int, name: str, kind: str = "LightingConsole") -> bytes:
    body = b"PLoc" + struct.pack("<H", tcp_port) + ascii_z(kind) + ascii_z(name) + ascii_z("Running")
    return citp(b"PINF", body)


def guid_from_bytes(raw: bytes) -> str:
    # Spec F says COM mixed-endian, but Capture 2026.1.8 sends plain big-endian bytes:
    # decoded this way the CaptureInstanceId equals the CSV Identifier / MVR uuid (tested 10 Dec 2026).
    return str(uuid.UUID(bytes=raw))


def guid_to_bytes(text: str) -> bytes:
    return uuid.UUID(text).bytes


def encode_fixture_list(fixtures: list[dict], kind: int = 0) -> bytes:
    """Build a FixtureList payload (the inverse of parse_fixture_list). Used by the offline tests."""
    out = struct.pack("<BH", kind, len(fixtures))
    for f in fixtures:
        out += struct.pack("<I", f.get("console_id", UNKNOWN_ID)) + ucs2_z(f["manufacturer"]) \
            + ucs2_z(f["fixture"]) + ucs2_z(f.get("mode", "")) \
            + struct.pack("<HB", f.get("channel_count", 1), int(f.get("is_dimmer", False)))
        out += struct.pack("<BBH", 1, 0x04, 16) + guid_to_bytes(f["identifier"])
        out += struct.pack("<BBH", int(f.get("patched", False)), f.get("universe", 1) - 1, f.get("address", 1) - 1)
        out += ucs2_z(f.get("unit", "")) + struct.pack("<H", f.get("channel", 0)) + ucs2_z(f.get("circuit", "")) \
            + ucs2_z(f.get("note", "")) + struct.pack("<6f", *f.get("position", [0, 0, 0]), *f.get("angles_rad", [0, 0, 0]))
    return out


# ---------- decoding ----------
class Reader:
    def __init__(self, data: bytes, pos: int = 0) -> None:
        self.data, self.pos = data, pos

    def take(self, fmt: str):
        values = struct.unpack_from("<" + fmt, self.data, self.pos)
        self.pos += struct.calcsize("<" + fmt)
        return values if len(values) > 1 else values[0]

    def raw(self, n: int) -> bytes:
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def ucs2(self) -> str:
        end = self.pos
        while self.data[end:end + 2] != b"\0\0":
            end += 2
        text = self.data[self.pos:end].decode("utf-16-le")
        self.pos = end + 2
        return text


def parse_fixture_list(payload: bytes) -> dict:
    r = Reader(payload)
    kind = r.take("B")
    count = r.take("H")
    fixtures = []
    for _ in range(count):
        f = {"console_id": r.take("I"), "manufacturer": r.ucs2(), "fixture": r.ucs2(), "mode": r.ucs2(),
             "channel_count": r.take("H"), "is_dimmer": bool(r.take("B")), "identifiers": {}}
        for _ in range(r.take("B")):
            id_type, size = r.take("B"), r.take("H")
            raw = r.raw(size)
            name = ID_TYPES.get(id_type, f"type{id_type}")
            f["identifiers"][name] = guid_from_bytes(raw) if size == 16 else raw.hex()
        f["identifier"] = f["identifiers"].get("CaptureInstanceId", "")
        f["patched"] = bool(r.take("B"))
        f["universe"] = r.take("B") + 1
        f["address"] = r.take("H") + 1
        f["unit"], f["channel"], f["circuit"], f["note"] = r.ucs2(), r.take("H"), r.ucs2(), r.ucs2()
        f["position"] = [round(v, 4) for v in r.take("3f")]
        f["angles_rad"] = [round(v, 5) for v in r.take("3f")]
        f["angles_deg"] = [round(math.degrees(v), 2) for v in f["angles_rad"]]
        fixtures.append(f)
    return {"type": {0: "existing", 1: "new", 2: "exchanged"}.get(kind, kind), "fixtures": fixtures}


def describe(code: int, payload: bytes) -> object:
    name = CAEX_NAMES.get(code, hex(code))
    if name == "EnterShow":
        return Reader(payload).ucs2()
    if name == "FixtureList":
        return parse_fixture_list(payload)
    if name == "NACK":
        return NACK_REASONS.get(payload[0], payload[0]) if payload else "?"
    if name in ("FixtureSelection", "FixtureRemove"):
        r = Reader(payload)
        n = r.take("H")
        return [r.take("I") for _ in range(n)]
    if name == "LiveViewStatus":
        r = Reader(payload)
        avail, width, height = r.take("BHH")
        return {"available": avail != 0, "view": {0: None, 1: "alpha", 2: "beta", 3: "gamma"}.get(avail, avail),
                "size": [width, height], "camera_position": list(r.take("3f")), "camera_focus": list(r.take("3f"))}
    if name == "LiveViewImage":
        r = Reader(payload)
        fmt, size = r.take("BI")
        return {"format": "jpeg" if fmt == 1 else fmt, "data": r.raw(size)}
    return payload[:64].hex()


# ---------- network ----------
def multicast_socket(timeout: float) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):  # macOS and Linux; Windows has no SO_REUSEPORT
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    s.bind(("", CITP_PORT))
    for group in CITP_GROUPS:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(group) + socket.inet_aton("0.0.0.0"))
    s.settimeout(timeout)
    return s


def discover(seconds: float = 4) -> list[dict]:
    peers: dict[tuple[str, int], dict] = {}
    s = multicast_socket(0.5)
    end = time.time() + seconds
    while time.time() < end:
        try:
            data, (ip, _) = s.recvfrom(65535)
        except socket.timeout:
            continue
        if data[:4] != b"CITP" or data[16:24] != b"PINFPLoc":
            continue
        port = struct.unpack_from("<H", data, 24)[0]
        kind, name, state = (p.decode("ascii", "replace") for p in data[26:].split(b"\0")[:3])
        peers[(ip, port)] = {"ip": ip, "tcp_port": port, "type": kind, "name": name, "state": state}
    s.close()
    return list(peers.values())


def find_capture(seconds: float = 4) -> dict:
    if os.environ.get("CAPTURE_HOST") and os.environ.get("CAPTURE_PORT"):
        return {"ip": os.environ["CAPTURE_HOST"], "tcp_port": int(os.environ["CAPTURE_PORT"]),
                "type": "Visualizer", "name": "Capture (CAPTURE_HOST)", "state": "Running"}
    for peer in discover(seconds):
        if peer["type"] == "Visualizer" and peer["name"].startswith("Capture") and peer["tcp_port"]:
            return peer
    raise CaptureError("No Capture PLoc seen on UDP 4809. Is Capture running, with CITP enabled?")


def recv_messages(buffer: bytearray):
    """Yield complete CITP messages from the TCP stream buffer."""
    while len(buffer) >= HEADER.size:
        size = struct.unpack_from("<I", buffer, 8)[0]
        if buffer[:4] != b"CITP" or size < HEADER.size:
            raise CaptureError(f"bad CITP stream: {bytes(buffer[:20]).hex()}")
        if len(buffer) < size:
            return
        message = bytes(buffer[:size])
        del buffer[:size]
        yield message


def announce(name: str, stop: threading.Event) -> None:
    """Multicast our PLoc every second so Capture lists this peer as a console."""
    if os.environ.get("CAPTURE_HOST"):
        return  # offline tests: no multicast
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
    while not stop.is_set():
        for group in CITP_GROUPS:
            s.sendto(ploc(0, name), (group, CITP_PORT))
        stop.wait(1)
    s.close()


class Session:
    """One TCP session with Capture. Use as a context manager, or keep it open and reuse it."""

    def __init__(self, peer: dict, name: str = PEER_NAME, verbose: bool = False) -> None:
        self.peer, self.verbose = peer, verbose
        self.lock = threading.RLock()
        self.stop = threading.Event()
        threading.Thread(target=announce, args=(name, self.stop), daemon=True).start()
        self.sock = socket.create_connection((peer["ip"], peer["tcp_port"]), timeout=5)
        self.sock.settimeout(0.3)
        self.buffer = bytearray()
        self.log: list[dict] = []
        self.show_name: str | None = None
        self.fixtures: list[dict] | None = None
        self.nacks: list[object] = []
        self.selection: list[int] | None = None
        self.live_status: dict | None = None
        self.live_image: dict | None = None
        self.sdmx_universes: list[int] = []
        self.sdmx_levels = False
        self.last_chbk = 0.0
        self.entered = False
        self.closed = False
        self.sock.sendall(citp(b"PINF", b"PNam" + ascii_z(name)))
        self.sock.sendall(ploc(0, name))

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def alive(self) -> bool:
        if self.closed:
            return False
        try:
            self.pump(0.2)
        except (OSError, CaptureError):
            self.closed = True
        return not self.closed

    def close(self) -> None:
        if self.closed:
            return
        try:
            if self.entered:
                self.send(caex(CODE["LeaveShow"]), "LeaveShow")
                self.pump(0.3)
        except OSError:
            pass
        finally:
            self.closed = True
            self.stop.set()
            self.sock.close()

    def _log(self, direction: str, msg: str, detail: object = "") -> None:
        if isinstance(detail, dict) and "data" in detail:
            detail = {**detail, "data": f"{len(detail['data'])} bytes"}
        self.log.append({"t": round(time.time(), 2), "dir": direction, "msg": msg, "detail": detail})
        del self.log[:-500]
        if self.verbose:
            print(f"  {direction:3} {msg}  {detail}", file=sys.stderr, flush=True)

    def start_sdmx(self, universes: list[int], levels: bool = False) -> None:
        """Announce DMX universes (1-based) so Capture reports and accepts their patch.
        levels=True also streams zero levels, which makes those fixtures dark in Capture."""
        self.sdmx_universes = [u - 1 for u in universes]
        self.sdmx_levels = levels
        self.sock.sendall(citp(b"SDMX", b"Capa" + struct.pack("<H", 0)))
        for index in self.sdmx_universes:
            self.sock.sendall(citp(b"SDMX", b"UNam" + struct.pack("<B", index) + ascii_z(f"Kiro U{index + 1}")))
        if levels:
            self.send_levels()
        self._log("out", f"SDMX universes {universes}" + (" with zero levels" if levels else ""))

    def send_levels(self) -> None:
        for index in self.sdmx_universes:
            self.sock.sendall(citp(b"SDMX", b"ChBk" + struct.pack("<BBHH", 0, index, 0, 512) + bytes(512)))
        self.last_chbk = time.time()

    def send(self, data: bytes, label: str) -> None:
        self._log("out", label)
        self.sock.sendall(data)

    def pump(self, seconds: float, until=None) -> None:
        end = time.time() + seconds
        while time.time() < end:
            if until is not None and until():
                return
            if self.sdmx_levels and time.time() - self.last_chbk > 0.5:
                self.send_levels()
            try:
                chunk = self.sock.recv(1 << 20)
            except socket.timeout:
                continue
            if not chunk:
                self._log("in", "connection closed")
                self.closed = True
                raise CaptureError("Capture closed the connection.")
            self.buffer += chunk
            for message in recv_messages(self.buffer):
                self.handle(message)

    def handle(self, message: bytes) -> None:
        content_type = message[16:20]
        request_index = struct.unpack_from("<H", message, 6)[0]
        if content_type != b"CAEX":
            self._log("in", f"{content_type.decode('ascii', 'replace')}/{message[20:24].decode('ascii', 'replace')}")
            return
        code = struct.unpack_from("<I", message, 20)[0]
        name = CAEX_NAMES.get(code, hex(code))
        detail = describe(code, message[24:])
        if name == "FixtureList":
            self.fixtures = detail["fixtures"]
            self._log("in", name, f"{detail['type']}, {len(detail['fixtures'])} fixtures")
            return
        self._log("in", name, detail)
        if name == "EnterShow":
            self.show_name = detail
        elif name == "LeaveShow":
            self.show_name = None
        elif name == "NACK":
            self.nacks.append(detail)
        elif name == "FixtureSelection":
            self.selection = detail
        elif name == "LiveViewStatus":
            self.live_status = detail
        elif name == "LiveViewImage":
            self.live_image = detail
        elif name == "FixtureListRequest":
            self.send(caex(CODE["NACK"], b"\x03", request_index), "NACK refused (Capture's FixtureListRequest)")

    def enter_show(self, name: str) -> None:
        self.send(caex(CODE["EnterShow"], ucs2_z(name)), f"EnterShow {name!r}")
        self.entered = True
        self.pump(2, until=lambda: self.show_name is not None)

    def request_list(self, timeout: float = 6) -> list[dict]:
        self.fixtures = None
        nacks_before = len(self.nacks)
        self.send(caex(CODE["FixtureListRequest"], request_index=1), "FixtureListRequest")
        self.pump(timeout, until=lambda: self.fixtures is not None or len(self.nacks) > nacks_before)
        if self.fixtures is None:
            raise CaptureError("Capture sent no FixtureList. Is a project open, with 'Project console link' "
                               "on (Automatic)?")
        return self.fixtures


# ---------- library API ----------
def open_session(sdmx: list[int] | None = None, verbose: bool = False, sdmx_levels: bool = False) -> Session:
    session = Session(find_capture(), verbose=verbose)
    try:
        if sdmx:
            session.start_sdmx(sdmx, levels=sdmx_levels)
            session.pump(1.0)
        session.enter_show("Kiro")
    except Exception:
        session.close()
        raise
    return session


class _Borrow:
    """Use the caller's session (left open) or a fresh one (closed afterwards)."""

    def __init__(self, session: Session | None, sdmx: list[int] | None, verbose: bool) -> None:
        self.given, self.sdmx, self.verbose, self.session = session, sdmx, verbose, None

    def __enter__(self) -> Session:
        if self.given is not None:
            self.given.lock.acquire()
            if self.sdmx and sorted(u - 1 for u in self.sdmx) != sorted(self.given.sdmx_universes):
                self.given.start_sdmx(self.sdmx)
                self.given.pump(1.0)
            self.given.pump(0.2)  # drain EnterShow/LeaveShow sent since the last call
            self.session = self.given
        else:
            self.session = open_session(self.sdmx, self.verbose)
        return self.session

    def __exit__(self, *_exc) -> None:
        if self.given is not None:
            self.given.lock.release()
        else:
            self.session.close()


def read_fixtures(sdmx: list[int] | None = None, verbose: bool = False, session: Session | None = None) -> dict:
    """Return {'show': open project name, 'patch_reported': bool, 'fixtures': [...]}."""
    with _Borrow(session, sdmx, verbose) as s:
        fixtures = s.request_list()
        return {"show": s.show_name, "patch_reported": bool(s.sdmx_universes), "fixtures": fixtures}


def write_allowed(show_name: str) -> bool:
    """Optional name filter: only active when CAPTURE_WRITE_ONLY is set (comma-separated fnmatch patterns)."""
    patterns = [p.strip() for p in os.environ.get("CAPTURE_WRITE_ONLY", "").split(",") if p.strip()]
    return not patterns or any(fnmatch.fnmatch(show_name.lower(), p.lower()) for p in patterns)


def _require_writable(show_name: str, session: Session) -> None:
    """Writes need the caller to name the project that is open in Capture (no wrong-project write)."""
    if not write_allowed(show_name):
        raise CaptureError(f"Refused: {show_name!r} does not match CAPTURE_WRITE_ONLY "
                           f"({os.environ.get('CAPTURE_WRITE_ONLY')}).")
    if session.show_name != show_name:
        raise CaptureError(f"Refused: Capture has {session.show_name!r} open, not {show_name!r}.")


def _parse_change(change: dict, current: dict) -> tuple[int, dict]:
    """Merge one requested change into the fixture's current values. Returns (ChangedFields, values)."""
    values = {"patched": int(current["patched"]), "universe": current["universe"] - 1,
              "address": current["address"] - 1, "unit": current["unit"], "channel": current["channel"],
              "circuit": current["circuit"], "note": current["note"],
              "position": list(current["position"]), "angles": list(current["angles_rad"])}
    changed = 0
    if change.get("channel") is not None:
        changed |= 0x04
        values["channel"] = int(change["channel"])
        if not 0 <= values["channel"] <= 0xFFFF:
            raise CaptureError(f"bad channel {change['channel']!r} (0-65535)")
    if change.get("patch") is not None:
        changed |= 0x01
        if str(change["patch"]).lower() in ("none", "", "unpatch"):
            values.update(patched=0, universe=0, address=0)
        else:
            univ, _, chan = str(change["patch"]).partition(".")
            values.update(patched=1, universe=int(univ) - 1, address=int(chan) - 1)
            if not (0 <= values["universe"] < 256 and 0 <= values["address"] < 512):
                raise CaptureError(f"bad patch {change['patch']!r}")
    if change.get("unit") is not None:
        changed |= 0x02
        values["unit"] = str(change["unit"])
    if change.get("circuit") is not None:
        changed |= 0x08
        values["circuit"] = str(change["circuit"])
    if change.get("note") is not None:
        changed |= 0x10
        values["note"] = str(change["note"])
    if change.get("position") is not None or change.get("angles_deg") is not None:
        changed |= 0x20
        if change.get("position") is not None:
            values["position"] = [float(v) for v in change["position"]]
        if change.get("angles_deg") is not None:
            values["angles"] = [math.radians(float(v)) for v in change["angles_deg"]]
    return changed, values


def _identify(session: Session, fixtures: list[dict]) -> dict[str, int]:
    """Give fixtures a console id (FixtureIdentify), preferring their Channel (the console FID).
    A fixture keeps its id unless the id differs from its Channel and that Channel is free.
    This is a write to the project."""
    used = {f["console_id"] for f in session.fixtures or [] if f["console_id"] != UNKNOWN_ID}
    assigned, records = {}, []
    for f in fixtures:
        if f["console_id"] != UNKNOWN_ID and (f["console_id"] == f["channel"] or not f["channel"]
                                              or f["channel"] in used):
            assigned[f["identifier"]] = f["console_id"]
            continue
        used.discard(f["console_id"])
        cid = f["channel"] if f["channel"] and f["channel"] not in used else max(used | {900000}) + 1
        used.add(cid)
        assigned[f["identifier"]] = cid
        records.append(guid_to_bytes(f["identifier"]) + struct.pack("<I", cid))
    if records:
        session.send(caex(CODE["FixtureIdentify"], struct.pack("<H", len(records)) + b"".join(records)),
                     f"FixtureIdentify x{len(records)}")
        session.pump(0.8)
    return assigned


def modify_fixtures(show_name: str, changes: list[dict], sdmx: list[int] | None = None,
                    dry_run: bool = True, verbose: bool = False, session: Session | None = None) -> dict:
    """Change fixtures in the open Capture project.

    changes: [{"identifier": GUID, "channel"?: int, "patch"?: "U.C"|"none", "unit"?: str,
               "circuit"?: str, "note"?: str, "position"?: [x, y, z] m, "angles_deg"?: [x, y, z]}]
    Patch changes need sdmx (the universes involved). Refused unless show_name is the open
    project (and matches CAPTURE_WRITE_ONLY if set). dry_run returns the plan without sending.
    Returns {'show', 'plan': [...], 'applied', 'after': [...], 'mismatches': [...], 'nacks': [...]}.
    Each plan item has a 'before' block that revert_plan() can restore.
    """
    if any(c.get("patch") is not None for c in changes) and not sdmx:
        raise CaptureError("Patch changes need sdmx universes, otherwise Capture ignores them.")
    with _Borrow(session, sdmx, verbose) as s:
        _require_writable(show_name, s)
        by_id = {f["identifier"]: f for f in s.request_list()}
        plan, targets = [], []
        for change in changes:
            current = by_id.get(change.get("identifier", ""))
            if current is None:
                raise CaptureError(f"Fixture {change.get('identifier')!r} not in Capture's list.")
            changed, values = _parse_change(change, current)
            if not changed:
                continue
            targets.append((current, changed, values, change))
            plan.append({"identifier": current["identifier"], "fixture": current["fixture"],
                         "before": {"channel": current["channel"],
                                    "patch": f"{current['universe']}.{current['address']}" if current["patched"] else "none",
                                    "unit": current["unit"], "circuit": current["circuit"], "note": current["note"],
                                    "position": current["position"],
                                    "angles_deg": current["angles_deg"]},
                         "change": {k: v for k, v in change.items() if k != "identifier" and v is not None}})
        nacks_before = len(s.nacks)
        result = {"show": s.show_name, "plan": plan, "applied": False, "after": [], "mismatches": [], "nacks": []}
        if dry_run or not targets:
            return result
        # Use the new Channel as console id when the fixture has none yet (it is the console FID).
        ids = _identify(s, [{**t[0], "channel": t[2]["channel"]} for t in targets])
        records = b""
        for current, changed, v, _change in targets:
            records += struct.pack("<IBBBH", ids[current["identifier"]], changed, v["patched"], v["universe"],
                                   v["address"]) + ucs2_z(v["unit"]) + struct.pack("<H", v["channel"]) \
                + ucs2_z(v["circuit"]) + ucs2_z(v["note"]) + struct.pack("<6f", *v["position"], *v["angles"])
        s.send(caex(CODE["FixtureModify"], struct.pack("<H", len(targets)) + records), f"FixtureModify x{len(targets)}")
        s.pump(1.2)
        after = {f["identifier"]: f for f in s.request_list()}
        result.update(applied=True, nacks=s.nacks[nacks_before:], after=[after.get(p["identifier"]) for p in plan])
        result["mismatches"] = _check_applied(targets, after, bool(s.sdmx_universes))
        return result


def _check_applied(targets, after: dict, patch_visible: bool) -> list[str]:
    problems = []
    for current, changed, v, _change in targets:
        a = after.get(current["identifier"])
        if a is None:
            problems.append(f"{current['identifier']}: missing after write")
            continue
        if changed & 0x04 and a["channel"] != v["channel"]:
            problems.append(f"{current['fixture']}: channel {a['channel']} != {v['channel']}")
        if changed & 0x01 and patch_visible:
            want = (bool(v["patched"]), v["universe"] + 1, v["address"] + 1) if v["patched"] else (False,)
            got = (a["patched"], a["universe"], a["address"]) if v["patched"] else (a["patched"],)
            if want != got:
                problems.append(f"{current['fixture']}: patch {got} != {want}")
        for bit, key in ((0x02, "unit"), (0x08, "circuit"), (0x10, "note")):
            if changed & bit and a[key] != v[key]:
                problems.append(f"{current['fixture']}: {key} {a[key]!r} != {v[key]!r}")
        if changed & 0x20 and math.dist(a["position"], v["position"]) > 0.001:
            problems.append(f"{current['fixture']}: position {a['position']} != {v['position']}")
    return problems


def revert_plan(show_name: str, plan: list[dict], sdmx: list[int] | None = None, dry_run: bool = True,
                verbose: bool = False, session: Session | None = None) -> dict:
    """Restore the 'before' values of a plan returned by modify_fixtures (only the fields it changed)."""
    changes = []
    for item in plan:
        back = {"identifier": item["identifier"]}
        for key in item["change"]:
            back[key] = item["before"][key]
        changes.append(back)
    if any("patch" in c for c in changes) and not sdmx:
        sdmx = [1, 2]
    return modify_fixtures(show_name, changes, sdmx, dry_run, verbose, session)


def select_fixtures(identifiers: list[str], show_name: str | None = None, verbose: bool = False,
                    session: Session | None = None) -> dict:
    """Select fixtures in Capture (FixtureSelection, in the given order). An empty list clears it.

    Selection addresses fixtures by console id. Fixtures without one can only be selected when
    show_name is given and writable, because assigning an id (FixtureIdentify) changes the project.
    """
    with _Borrow(session, None, verbose) as s:
        by_id = {f["identifier"]: f for f in s.request_list()}
        missing = [i for i in identifiers if i not in by_id]
        if missing:
            raise CaptureError(f"Not in Capture's list: {missing}")
        wanted = [by_id[i] for i in identifiers]
        without = [f["identifier"] for f in wanted if f["console_id"] == UNKNOWN_ID]
        if without:
            if not show_name:
                raise CaptureError(f"{len(without)} fixture(s) have no console id yet; selecting them assigns one "
                                   "(a change to the project). Pass a writable show_name to allow it.")
            _require_writable(show_name, s)
        ids = _identify(s, wanted)
        console_ids = [ids[f["identifier"]] for f in wanted]
        s.send(caex(CODE["FixtureSelection"], struct.pack("<H", len(console_ids))
                    + b"".join(struct.pack("<I", c) for c in console_ids)), f"FixtureSelection {console_ids}")
        s.pump(0.5)
        return {"show": s.show_name, "selected": [{"identifier": f["identifier"], "fixture": f["fixture"],
                                                   "console_id": ids[f["identifier"]]} for f in wanted],
                "assigned_console_ids": len(without), "nacks": s.nacks[-3:]}


def live_view_status(verbose: bool = False, session: Session | None = None) -> dict:
    with _Borrow(session, None, verbose) as s:
        s.live_status, before = None, len(s.nacks)
        s.send(caex(CODE["GetLiveViewStatus"]), "GetLiveViewStatus")
        s.pump(3, until=lambda: s.live_status is not None or len(s.nacks) > before)
        if s.live_status is None:
            raise CaptureError(f"No LiveViewStatus (NACK: {s.nacks[before:]})")
        return s.live_status


def live_view_image(out: Path, width: int = 1280, height: int = 720, camera_position: list[float] | None = None,
                    camera_focus: list[float] | None = None, verbose: bool = False,
                    session: Session | None = None) -> dict:
    """Write a JPEG of Capture's first view in live mode. Camera defaults to the view's own camera."""
    with _Borrow(session, None, verbose) as s:
        status = live_view_status(session=s)
        if not status["available"]:
            raise CaptureError("No view is in live mode in Capture (set one view to Live).")
        pos = camera_position or status["camera_position"]
        focus = camera_focus or status["camera_focus"]
        s.live_image, before = None, len(s.nacks)
        s.send(caex(CODE["GetLiveViewImage"], struct.pack("<BHH", 1, width, height) + struct.pack("<6f", *pos, *focus)),
               f"GetLiveViewImage {width}x{height}")
        s.pump(8, until=lambda: s.live_image is not None or len(s.nacks) > before)
        if s.live_image is None:
            raise CaptureError(f"No LiveViewImage (NACK: {s.nacks[before:]})")
        out = Path(out)
        if out.exists():
            raise CaptureError(f"{out} exists; choose another name.")
        out.write_bytes(s.live_image["data"])
        return {"path": str(out), "bytes": len(s.live_image["data"]), "view": status["view"],
                "requested": [width, height], "camera_position": pos, "camera_focus": focus}


# ---------- CLI ----------
def _print_fixtures(fixtures: list[dict]) -> None:
    print("console_id\tch\tunit\taddr\tpatched\tfixture\tmode\tposition\tangles_deg\tidentifier")
    for f in fixtures:
        print(f"{f['console_id']:#x}\t{f['channel']}\t{f['unit']}\t{f['universe']}.{f['address']}\t"
              f"{f['patched']}\t{f['manufacturer']} {f['fixture']}\t{f['mode']}\t{f['position']}\t"
              f"{f['angles_deg']}\t{f['identifier']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sdmx", help="announce these DMX universes, e.g. 1,2; needed to read or change the patch")
    parser.add_argument("-v", "--verbose", action="store_true", help="log messages to stderr")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("discover")
    p_list = sub.add_parser("list")
    p_list.add_argument("--json")
    p_mod = sub.add_parser("modify")
    p_mod.add_argument("--show-name", required=True)
    p_mod.add_argument("--identifier", required=True)
    p_mod.add_argument("--channel", type=int)
    p_mod.add_argument("--patch", help="U.C (1-based), or 'none' to unpatch")
    p_mod.add_argument("--unit")
    p_mod.add_argument("--position", help="x,y,z in metres (Capture axes: Y up, Z downstage)")
    p_mod.add_argument("--angles-deg", help="x,y,z Euler angles in degrees")
    p_mod.add_argument("--dry-run", action="store_true")
    p_sel = sub.add_parser("select")
    p_sel.add_argument("identifiers", nargs="*")
    p_sel.add_argument("--show-name", help="allow assigning console ids on this writable project")
    p_live = sub.add_parser("liveview")
    p_live.add_argument("out")
    p_live.add_argument("--width", type=int, default=1280)
    p_live.add_argument("--height", type=int, default=720)
    args = parser.parse_args()
    sdmx = [int(u) for u in args.sdmx.split(",")] if args.sdmx else None
    try:
        if args.cmd == "discover":
            for peer in discover():
                print(peer)
            return 0
        if args.cmd == "list":
            data = read_fixtures(sdmx, args.verbose)
            print(f"{data['show']}: {len(data['fixtures'])} fixtures"
                  + ("" if sdmx else " (patch not reported: use --sdmx 1,2)"))
            _print_fixtures(data["fixtures"])
            if args.json:
                with open(args.json, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, indent=1, ensure_ascii=False)
            return 0
        if args.cmd == "select":
            print(json.dumps(select_fixtures(args.identifiers, args.show_name, args.verbose), indent=1))
            return 0
        if args.cmd == "liveview":
            print(json.dumps(live_view_image(Path(args.out), args.width, args.height, verbose=args.verbose), indent=1))
            return 0
        change = {"identifier": args.identifier, "channel": args.channel, "patch": args.patch, "unit": args.unit,
                  "position": args.position.split(",") if args.position else None,
                  "angles_deg": args.angles_deg.split(",") if args.angles_deg else None}
        result = modify_fixtures(args.show_name, [change], sdmx, args.dry_run, args.verbose)
        print(json.dumps(result, indent=1, ensure_ascii=False))
        return 1 if result["mismatches"] else 0
    except CaptureError as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
