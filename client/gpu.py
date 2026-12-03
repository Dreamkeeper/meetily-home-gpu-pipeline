"""Where the GPU transcription service runs, from config.json `mode`.

- "remote" (default): on another PC (the GPU box), reached through an SSH tunnel on 127.0.0.1:<local_port>
  that the watcher opens and keeps open.
- "single_pc": on this PC, at 127.0.0.1:<service_port> (default 8765). Nothing ever starts SSH: no tunnel,
  no SSH server, no Tailscale, no inbound firewall rule.

Every client module (watcher, reminders, voice) takes the service address and token from here.
"""
import json
import pathlib
import socket

HERE = pathlib.Path(__file__).resolve().parent
CONFIG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))

MODES = ("remote", "single_pc")
MODE = CONFIG.get("mode", "remote")
if MODE not in MODES:
    raise SystemExit(f"config.json: mode must be one of {MODES}, not {MODE!r}")
SINGLE_PC = MODE == "single_pc"

PORT = int(CONFIG.get("service_port", 8765)) if SINGLE_PC else int(CONFIG["local_port"])
BASE = f"http://127.0.0.1:{PORT}"
# The watcher's single-instance guard binds the port below the tunnel port (18764 by default) in both modes
GUARD_PORT = int(CONFIG.get("local_port", 18765)) - 1
if SINGLE_PC and GUARD_PORT == PORT:
    raise SystemExit("config.json: local_port - 1 must differ from service_port")

CLIENT_TOKEN = HERE / "secrets" / "service_token.txt"
SERVER_TOKEN = HERE.parent / "server" / "service_token.txt"


def token():
    """Bearer token of the job API. On a single PC the client may share the server's own token file."""
    for path in (CLIENT_TOKEN, SERVER_TOKEN) if SINGLE_PC else (CLIENT_TOKEN,):
        if path.exists():
            return path.read_text(encoding="ascii").strip()
    raise SystemExit(f"service token missing: create {CLIENT_TOKEN}"
                     + (f" or {SERVER_TOKEN}" if SINGLE_PC else ""))


def headers():
    return {"Authorization": f"Bearer {token()}"}


def port_open():
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", PORT)) == 0
