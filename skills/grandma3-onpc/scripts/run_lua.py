#!/usr/bin/env python3
"""Run a Lua file in grandMA3 onPC over OSC and print the file it writes.

Convention: the Lua file writes its results to the same path with a .txt suffix and ends the
file with a line starting with DONE. Standard library only (no python-osc).

Usage:
  python3 run_lua.py script.lua [--wait 20] [--host 127.0.0.1] [--port 8000]
Exit 0 when DONE was read, 2 when onPC is not listening, 3 on timeout.
"""
from __future__ import annotations

import argparse
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path


def _osc_string(text: str) -> bytes:
    raw = text.encode("utf-8") + b"\0"
    return raw + b"\0" * (-len(raw) % 4)


def osc_cmd(command: str) -> bytes:
    """OSC message /cmd with one string argument (grandMA3 runs it on its command line)."""
    return _osc_string("/cmd") + _osc_string(",s") + _osc_string(command)


def onpc_listening(port: int) -> bool:
    if not shutil.which("lsof"):
        return True
    out = subprocess.run(["lsof", "-nP", f"-iUDP:{port}"], capture_output=True, text=True, timeout=10).stdout
    return "app_gma3" in out or "grandMA3" in out


def run(lua: Path, wait: float = 20, host: str = "127.0.0.1", port: int = 8000) -> str:
    lua = lua.resolve()
    out = lua.with_suffix(".txt")
    if host in ("127.0.0.1", "localhost") and not onpc_listening(port):
        raise ConnectionError(f"grandMA3 onPC is not listening on UDP {port}. Open onPC and enable OSC input "
                              "(Menu > In & Out > OSC: Enable Input, Receive Command, interface 127.0.0.1).")
    if out.exists():
        out.unlink()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(osc_cmd(f'LuaFile "{lua}"'), (host, port))
    end = time.time() + wait
    while time.time() < end:
        time.sleep(0.5)
        if out.exists():
            text = out.read_text(errors="replace")
            if any(line.startswith("DONE") for line in text.splitlines()):
                return text
    raise TimeoutError(f"No DONE in {out} after {wait:.0f} s. A dialog open in onPC blocks OSC commands.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("lua", type=Path)
    parser.add_argument("--wait", type=float, default=20)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    try:
        print(run(args.lua, args.wait, args.host, args.port), end="")
        return 0
    except ConnectionError as error:
        print(error, file=sys.stderr)
        return 2
    except TimeoutError as error:
        print(error, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
