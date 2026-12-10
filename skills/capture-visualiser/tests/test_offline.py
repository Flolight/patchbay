#!/usr/bin/env python3
"""Offline tests: a fake Capture that reproduces the CAEX behaviour observed on Capture 2026.1.8
(10 Dec 2026), plus the file readers and the import-file checks. Standard library only.

Run: python3 -m unittest discover -s ~/.kiro/skills/capture-visualiser/tests -v
"""
from __future__ import annotations

import csv
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import caex_peer as c  # noqa: E402
from capture_formats import parse_length_m, read_csv, read_gltf, read_mvr  # noqa: E402

ID_A = "0a1b2c3d-0000-4000-8000-00000000000a"
ID_B = "0a1b2c3d-0000-4000-8000-00000000000b"


def fixture(identifier, channel=0, patched=False, universe=1, address=1, console_id=c.UNKNOWN_ID):
    return {"identifier": identifier, "manufacturer": "Algam", "fixture": "Event Par", "mode": "6 Channel",
            "channel_count": 6, "channel": channel, "patched": patched, "universe": universe, "address": address,
            "console_id": console_id, "position": [-1.0625, 1.15, 6.8056], "angles_rad": [3.14159, 0, 0]}


class FakeCapture:
    """Behaviour seen live: answers FixtureListRequest only after the peer's EnterShow; reports and
    applies patch only for universes the peer announced with SDMX/UNam; FixtureModify needs a console
    id set by FixtureIdentify; GUIDs are big-endian on the wire."""

    def __init__(self, show="caex_throwaway_test", fixtures=None):
        self.show, self.fixtures = show, fixtures or []
        self.selected, self.received = None, []
        self.server = socket.socket()
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(4)
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        announced, entered, buf = set(), False, bytearray()
        conn.sendall(c.caex(c.CODE["EnterShow"], c.ucs2_z(self.show)))
        while True:
            try:
                chunk = conn.recv(65536)
            except OSError:
                return
            if not chunk:
                return
            buf += chunk
            for msg in c.recv_messages(buf):
                kind, sub = msg[16:20], msg[20:24]
                if kind == b"SDMX" and sub == b"UNam":
                    announced.add(msg[24])
                    continue
                if kind != b"CAEX":
                    continue
                code = struct.unpack_from("<I", msg, 20)[0]
                name, payload = c.CAEX_NAMES.get(code), msg[24:]
                self.received.append(name)
                if name == "EnterShow":
                    entered = True
                elif name == "FixtureListRequest" and entered:
                    view = [{**f, "patched": f["patched"] and (f["universe"] - 1) in announced} if announced
                            else {**f, "patched": False, "universe": 1, "address": 1} for f in self.fixtures]
                    conn.sendall(c.caex(c.CODE["FixtureList"], c.encode_fixture_list(view)))
                elif name == "FixtureIdentify":
                    r = c.Reader(payload)
                    for _ in range(r.take("H")):
                        guid, cid = c.guid_from_bytes(r.raw(16)), r.take("I")
                        for f in self.fixtures:
                            if f["identifier"] == guid:
                                f["console_id"] = cid
                elif name == "FixtureModify":
                    self._modify(c.Reader(payload), announced)
                elif name == "FixtureSelection":
                    r = c.Reader(payload)
                    self.selected = [r.take("I") for _ in range(r.take("H"))]
                elif name == "GetLiveViewStatus":
                    conn.sendall(c.caex(c.CODE["LiveViewStatus"], struct.pack("<BHH6f", 0, 0, 0, 0, 0, 0, 0, 0, 0)))

    def _modify(self, r, announced):
        for _ in range(r.take("H")):
            cid, changed, patched, universe, address = r.take("IBBBH")
            unit, channel, circuit, note = r.ucs2(), r.take("H"), r.ucs2(), r.ucs2()
            pos, ang = list(r.take("3f")), list(r.take("3f"))
            f = next((x for x in self.fixtures if x["console_id"] == cid), None)
            if f is None:
                continue
            if changed & 0x01 and universe in announced:
                f.update(patched=bool(patched), universe=universe + 1, address=address + 1)
            if changed & 0x02:
                f["unit"] = unit
            if changed & 0x04:
                f["channel"] = channel
            if changed & 0x08:
                f["circuit"] = circuit
            if changed & 0x10:
                f["note"] = note
            if changed & 0x20:
                f["position"], f["angles_rad"] = pos, ang

    def close(self):
        self.server.close()


class CaexTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeCapture(fixtures=[fixture(ID_A, 7001, True, 1, 90, console_id=7001), fixture(ID_B)])
        os.environ.update(CAPTURE_HOST="127.0.0.1", CAPTURE_PORT=str(self.fake.port),
                          )
        os.environ.pop("CAPTURE_WRITE_ONLY", None)

    def tearDown(self):
        self.fake.close()
        for key in ("CAPTURE_HOST", "CAPTURE_PORT"):
            os.environ.pop(key, None)

    def test_guid_round_trip_is_big_endian(self):
        self.assertEqual(c.guid_from_bytes(bytes.fromhex(ID_A.replace("-", ""))), ID_A)
        self.assertEqual(c.guid_from_bytes(c.guid_to_bytes(ID_A)), ID_A)

    def test_list_without_sdmx_hides_patch(self):
        data = c.read_fixtures()
        self.assertEqual(data["show"], "caex_throwaway_test")
        self.assertEqual({f["identifier"] for f in data["fixtures"]}, {ID_A, ID_B})
        self.assertFalse(any(f["patched"] for f in data["fixtures"]))
        self.assertFalse(data["patch_reported"])

    def test_list_with_sdmx_reports_patch(self):
        a = next(f for f in c.read_fixtures(sdmx=[1, 2])["fixtures"] if f["identifier"] == ID_A)
        self.assertEqual((a["patched"], a["universe"], a["address"]), (True, 1, 90))

    def test_optional_name_filter_refuses_when_set(self):
        self.fake.show = "real_show_2026"
        os.environ["CAPTURE_WRITE_ONLY"] = "*test*"
        self.addCleanup(os.environ.pop, "CAPTURE_WRITE_ONLY", None)
        with self.assertRaises(c.CaptureError):
            c.modify_fixtures("real_show_2026", [{"identifier": ID_A, "channel": 1}], dry_run=False)
        self.assertNotIn("FixtureModify", self.fake.received)

    def test_write_allowed_on_any_open_project_without_filter(self):
        self.fake.show = "real_show_2026"
        result = c.modify_fixtures("real_show_2026", [{"identifier": ID_A, "channel": 7010}], dry_run=False)
        self.assertEqual(result["after"][0]["channel"], 7010)

    def test_write_refused_when_name_differs_from_open_project(self):
        with self.assertRaises(c.CaptureError):
            c.modify_fixtures("other_test", [{"identifier": ID_A, "channel": 1}], dry_run=False)
        self.assertNotIn("FixtureModify", self.fake.received)

    def test_dry_run_sends_nothing(self):
        result = c.modify_fixtures("caex_throwaway_test", [{"identifier": ID_A, "channel": 7002}])
        self.assertFalse(result["applied"])
        self.assertEqual(result["plan"][0]["before"]["channel"], 7001)
        self.assertNotIn("FixtureModify", self.fake.received)

    def test_patch_change_without_sdmx_is_refused(self):
        with self.assertRaises(c.CaptureError):
            c.modify_fixtures("caex_throwaway_test", [{"identifier": ID_A, "patch": "1.100"}], dry_run=False)

    def test_write_identifies_then_modifies_and_reads_back(self):
        result = c.modify_fixtures("caex_throwaway_test", [{"identifier": ID_B, "channel": 2202, "patch": "2.226"}],
                                   sdmx=[1, 2], dry_run=False)
        self.assertTrue(result["applied"])
        self.assertEqual(result["mismatches"], [])
        after = result["after"][0]
        self.assertEqual((after["channel"], after["patched"], after["universe"], after["address"]), (2202, True, 2, 226))
        self.assertLess(self.fake.received.index("FixtureIdentify"), self.fake.received.index("FixtureModify"))

    def test_unit_circuit_note_written_and_reverted(self):
        session = c.open_session()
        try:
            result = c.modify_fixtures("caex_throwaway_test", [{"identifier": ID_A, "unit": "U7", "circuit": "L9",
                                                               "note": "test"}], dry_run=False, session=session)
            self.assertEqual(result["mismatches"], [])
            a = result["after"][0]
            self.assertEqual((a["unit"], a["circuit"], a["note"]), ("U7", "L9", "test"))
            back = c.revert_plan("caex_throwaway_test", result["plan"], dry_run=False, session=session)
        finally:
            session.close()
        b = back["after"][0]
        self.assertEqual((b["unit"], b["circuit"], b["note"]), ("", "", ""))

    def test_console_id_follows_new_channel(self):
        self.fake.fixtures[0]["console_id"] = 900001
        self.fake.fixtures[0]["channel"] = 2201
        result = c.modify_fixtures("caex_throwaway_test", [{"identifier": ID_A, "channel": 2201}], dry_run=False)
        self.assertEqual(result["after"][0]["console_id"], 2201)

    def test_revert_restores_before_values(self):
        session = c.open_session(sdmx=[1, 2])
        try:
            result = c.modify_fixtures("caex_throwaway_test", [{"identifier": ID_A, "channel": 7004, "patch": "none"}],
                                       sdmx=[1, 2], dry_run=False, session=session)
            back = c.revert_plan("caex_throwaway_test", result["plan"], sdmx=[1, 2], dry_run=False, session=session)
        finally:
            session.close()
        a = back["after"][0]
        self.assertEqual((a["channel"], a["patched"], a["universe"], a["address"]), (7001, True, 1, 90))

    def test_mismatch_reported_when_capture_ignores_patch(self):
        session = c.open_session(sdmx=[1])  # universe 2 not announced: the fake ignores 2.x patches
        try:
            result = c.modify_fixtures("caex_throwaway_test", [{"identifier": ID_A, "patch": "2.10"}],
                                       sdmx=[1], dry_run=False, session=session)
        finally:
            session.close()
        self.assertTrue(result["mismatches"])

    def test_select_needs_writable_project_for_unidentified_fixture(self):
        with self.assertRaises(c.CaptureError):
            c.select_fixtures([ID_B])
        self.assertEqual(c.select_fixtures([ID_A])["selected"][0]["console_id"], 7001)
        self.assertEqual(self.fake.selected, [7001])

    def test_live_view_unavailable_is_an_error(self):
        self.assertFalse(c.live_view_status()["available"])
        with self.assertRaises(c.CaptureError):
            c.live_view_image(Path(tempfile.mkdtemp()) / "x.jpg")

    def test_shared_session_is_reused(self):
        session = c.open_session()
        try:
            c.read_fixtures(session=session)
            c.read_fixtures(session=session)
        finally:
            session.close()
        self.assertEqual(self.fake.received.count("EnterShow"), 1)


class FileTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_parse_length_decimal_comma(self):
        self.assertEqual(parse_length_m("-2,25m"), -2.25)
        self.assertIsNone(parse_length_m(""))

    def _export(self, rows):
        header = ["Fixture", "Channel", "DMX Universe", "DMX Channel", "DMX Channels", "Layer",
                  "Position X", "Position Y", "Position Z", "Identifier"]
        path = self.dir / "export.csv"
        with path.open("w", newline="", encoding="utf-8") as h:
            w = csv.writer(h, lineterminator="\r\n")
            w.writerow(header)
            w.writerows(rows)
        return path

    def _build(self, export, changes_rows=None):
        cmd = [sys.executable, str(SCRIPTS / "build_import_csv.py"), "--export", str(export),
               "--out", str(self.dir / "out.csv"), "--force"]
        if changes_rows:
            ch = self.dir / "changes.csv"
            with ch.open("w", newline="") as h:
                csv.writer(h).writerows([["Identifier", "Channel", "DMX Universe", "DMX Channel"], *changes_rows])
            cmd += ["--changes", str(ch)]
        return subprocess.run(cmd, capture_output=True, text=True)

    def test_build_refuses_overlap_and_duplicate_channel(self):
        export = self._export([["Mac", "", "1", "54", "18", "Spots", "0m", "0m", "0m", ID_A],
                               ["Mac", "", "1", "60", "18", "Spots", "1m", "0m", "0m", ID_B]])
        self.assertEqual(self._build(export).returncode, 1)
        fixed = self._build(export, [[ID_B, "", "1", "72"]])
        self.assertEqual(fixed.returncode, 0, fixed.stdout)
        dup = self._build(export, [[ID_A, "301", "", ""], [ID_B, "301", "1", "72"]])
        self.assertEqual(dup.returncode, 1)

    def test_build_leaves_out_unpatched_rows_and_uses_crlf(self):
        export = self._export([["Par", "", "1", "1", "6", "Pars", "0m", "0m", "0m", ID_A],
                               ["Par", "", "", "", "", "Pars", "0m", "0m", "0m", ID_B]])
        self.assertEqual(self._build(export).returncode, 0)
        data = (self.dir / "out.csv").read_bytes()
        self.assertIn(b"\r\n", data)
        self.assertNotIn(ID_B.encode(), data)

    def test_read_csv_and_mvr_and_gltf(self):
        export = self._export([["Par", "5", "2", "10", "6", "Pars", "1,5m", "2m", "-3m", ID_A]])
        f = read_csv(export)[0]
        self.assertEqual((f["channel"], f["universe"], f["address"], f["pos_m"]), (5, 2, 10, (1.5, 2.0, -3.0)))
        mvr = self.dir / "t.mvr"
        with zipfile.ZipFile(mvr, "w") as z:
            z.writestr("GeneralSceneDescription.xml",
                       f'<GeneralSceneDescription><Scene><Layers><Layer><ChildList><Fixture uuid="{ID_A}" name="Par">'
                       "<Matrix>{1,0,0}{0,1,0}{0,0,1}{1000,2000,3000}</Matrix><FixtureID>0</FixtureID>"
                       '<Addresses><Address break="0">522</Address></Addresses></Fixture></ChildList></Layer>'
                       "</Layers></Scene></GeneralSceneDescription>")
        m = read_mvr(mvr)[0]
        self.assertEqual((m["channel"], m["universe"], m["address"], m["pos_m"]), (None, 2, 10, (1.0, 2.0, 3.0)))
        gltf = self.dir / "t.gltf"
        gltf.write_text(json.dumps({"nodes": [{"translation": [1, 2, 3], "extensions": {"CAPTURE_model": {
            "identifier": ID_A, "fixture": {"manufacturer": "G", "name": "Par", "channel": 1,
                                            "patch": [{"name": "m", "channel_count": 1, "universe": 1, "channel": 7}]}}}}]}))
        g = read_gltf(gltf)[0]
        self.assertEqual((g["channel"], g["address"], g["pos_m"]), (1, 7, (1.0, 2.0, 3.0)))


class SyncTests(unittest.TestCase):
    def test_sync_report_and_proposals(self):
        d = Path(tempfile.mkdtemp())
        mvr = d / "cap.mvr"
        body = "".join(
            f'<Fixture uuid="{uid}" name="Par"><Matrix>{{1,0,0}}{{0,1,0}}{{0,0,1}}{{{x},{y},1150}}</Matrix>'
            f'<FixtureID>{fid}</FixtureID><Addresses><Address break="0">{addr}</Address></Addresses></Fixture>'
            for uid, fid, addr, x, y in [(ID_A, 101, 1, 0, 0), (ID_B, 0, 0, 2000, -6000)])
        with zipfile.ZipFile(mvr, "w") as z:
            z.writestr("GeneralSceneDescription.xml", "<GeneralSceneDescription><Scene><Layers><Layer><ChildList>"
                       + body + "</ChildList></Layer></Layers></Scene></GeneralSceneDescription>")
        tsv = d / "ma3.tsv"
        tsv.write_text("101\t0.0\t0.0\t1.15\tPar 1\t1.001\n2201\t2.0\t-6.0\t1.05\tPar 2\t2.220\nDONE\ttrue\tnil\n")
        out = d / "proposals.csv"
        proc = subprocess.run([sys.executable, str(SCRIPTS / "capture_ma3_sync.py"), "--capture", str(mvr),
                               "--ma3-tsv", str(tsv), "--proposals-csv", str(out), "--json", str(d / "r.json")],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)  # 2201 is missing in Capture
        report = json.loads((d / "r.json").read_text())
        self.assertEqual(report["in_sync"], [101])
        self.assertEqual([(p["fid"], p["identifier"], p["ma3_addr"]) for p in report["proposals"]],
                         [(2201, ID_B, "2.220")])
        rows = list(csv.reader(out.open()))
        self.assertEqual(rows[1], [ID_B, "2201", "2", "220"])


if __name__ == "__main__":
    unittest.main()
