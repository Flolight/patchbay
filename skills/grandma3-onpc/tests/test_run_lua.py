"""Offline tests for run_lua.py, with a fake onPC that listens for OSC on a local UDP port.

Run: python3 -m unittest discover -s skills/grandma3-onpc/tests -v
"""
from __future__ import annotations

import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import run_lua  # noqa: E402


def parse_osc(packet: bytes) -> tuple[str, str, str]:
    """Split an OSC message into (address, type tags, first string argument)."""
    parts, i = [], 0
    while i < len(packet) and len(parts) < 3:
        end = packet.index(b"\0", i)
        parts.append(packet[i:end].decode())
        i = end + 1
        i += -i % 4
    return tuple(parts)  # type: ignore[return-value]


class FakeOnPC(threading.Thread):
    """Receives one OSC packet; if `reply` is set, writes it to the Lua file's .txt."""

    def __init__(self, reply: str | None):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(5)
        self.port = self.sock.getsockname()[1]
        self.reply = reply
        self.received: tuple[str, str, str] | None = None

    def run(self):
        try:
            packet, _ = self.sock.recvfrom(4096)
        except OSError:
            return
        finally:
            self.sock.close()
        self.received = parse_osc(packet)
        if self.reply is not None:
            path = self.received[2].removeprefix('LuaFile "').removesuffix('"')
            Path(path).with_suffix(".txt").write_text(self.reply)


class OscEncodingTest(unittest.TestCase):
    def test_osc_cmd_is_padded_and_parsable(self):
        packet = run_lua.osc_cmd('LuaFile "/tmp/a b.lua"')
        self.assertEqual(len(packet) % 4, 0)
        self.assertEqual(parse_osc(packet), ("/cmd", ",s", 'LuaFile "/tmp/a b.lua"'))

    def test_padding_for_lengths_that_are_multiples_of_four(self):
        # "abc" + NUL is 4 bytes: no extra padding; "abcd" + NUL needs 3 more.
        self.assertEqual(run_lua._osc_string("abc"), b"abc\0")
        self.assertEqual(run_lua._osc_string("abcd"), b"abcd\0\0\0\0")


@mock.patch.object(run_lua, "onpc_listening", return_value=True)
class RunTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.lua = Path(self.dir.name) / "probe.lua"
        self.lua.write_text("-- probe\n")

    def tearDown(self):
        self.dir.cleanup()

    def test_returns_output_when_done_is_written(self, _listening):
        fake = FakeOnPC("fid\tname\n101\tSpot\nDONE\n")
        fake.start()
        text = run_lua.run(self.lua, wait=5, port=fake.port)
        fake.join(5)
        self.assertIn("101\tSpot", text)
        self.assertEqual(fake.received[0], "/cmd")
        self.assertEqual(fake.received[2], f'LuaFile "{self.lua.resolve()}"')

    def test_stale_output_is_removed_before_sending(self, _listening):
        self.lua.with_suffix(".txt").write_text("old run\nDONE\n")
        fake = FakeOnPC(None)  # receives the command but never answers
        fake.start()
        with self.assertRaises(TimeoutError):
            run_lua.run(self.lua, wait=1, port=fake.port)
        fake.join(5)
        self.assertFalse(self.lua.with_suffix(".txt").exists())

    def test_timeout_when_done_is_missing(self, _listening):
        fake = FakeOnPC("partial output\n")
        fake.start()
        with self.assertRaises(TimeoutError):
            run_lua.run(self.lua, wait=1, port=fake.port)
        fake.join(5)


class NotListeningTest(unittest.TestCase):
    def test_connection_error_and_exit_code_2(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(run_lua, "onpc_listening", return_value=False):
            lua = Path(d) / "probe.lua"
            lua.write_text("")
            with self.assertRaises(ConnectionError):
                run_lua.run(lua, wait=1)
            with mock.patch.object(sys, "argv", ["run_lua.py", str(lua), "--wait", "1"]), \
                    mock.patch("sys.stderr"):
                self.assertEqual(run_lua.main(), 2)

    def test_remote_host_skips_the_local_check(self):
        with mock.patch.object(run_lua, "onpc_listening") as listening, \
                tempfile.TemporaryDirectory() as d:
            lua = Path(d) / "probe.lua"
            lua.write_text("")
            with self.assertRaises(TimeoutError):
                run_lua.run(lua, wait=0.6, host="192.0.2.1", port=9)  # TEST-NET, nothing answers
            listening.assert_not_called()


if __name__ == "__main__":
    unittest.main()
