"""Bitrix24: find the calendar event a recording belongs to and save its participants.

Two sources, the first one configured wins:
- secrets/bitrix_mcp.json: a BitrixTasks-style MCP server (tools my_calendar, calendar_event_get, bitrix_read),
  read with the OAuth session mcp-remote stored for this Windows user. For portals where incoming
  webhooks are switched off. See secrets/README.md.
- secrets/bitrix_webhook.txt: an incoming webhook (Bitrix24 -> Разработчикам -> Другое -> Входящий вебхук,
  permissions: calendar, user) with its URL https://<portal>/rest/<id>/<key>/.
Without either file this module does nothing.

  python bitrix.py <meeting_out_dir> <meetily_meeting_dir>   # manual run for one meeting
"""
import datetime as dt
import json
import os
import pathlib
import re
import subprocess
import sys

import requests

import render

HERE = pathlib.Path(__file__).resolve().parent
WEBHOOK_FILE = HERE / "secrets" / "bitrix_webhook.txt"
MCP_FILE = HERE / "secrets" / "bitrix_mcp.json"


def _webhook():
    if not WEBHOOK_FILE.exists():
        return None
    url = WEBHOOK_FILE.read_text(encoding="utf-8-sig").strip()
    # Bitrix24 shows the webhook with an example method appended (".../profile.json"); keep the base
    url = re.sub(r"/[a-z0-9_.]+\.json$", "", url, flags=re.I)
    return url if url.endswith("/") else url + "/"


def _call(base, method, params=None):
    r = requests.post(f"{base}{method}.json", json=params or {}, timeout=30)
    r.raise_for_status()
    data = r.json()
    if "error" in data:
        raise RuntimeError(f"Bitrix24 {method}: {data.get('error_description') or data['error']}")
    return data["result"]


def configured():
    return MCP_FILE.is_file() or WEBHOOK_FILE.is_file()


def _mcp_sdk(cfg):
    """The mcp-remote module with connectToRemoteServer: `sdk` as given, or found in `mcp_remote_dir`."""
    if cfg.get("sdk"):
        return cfg["sdk"]
    dist = pathlib.Path(cfg["mcp_remote_dir"]) / "dist"
    for chunk in sorted(dist.glob("chunk-*.js")):
        code = chunk.read_text(encoding="utf-8", errors="ignore")
        if "connectToRemoteServer" in code and "hasUsableTokens" in code:
            return str(chunk)
    raise RuntimeError("MCP_SDK_NOT_FOUND")


def _mcp(request):
    cfg = json.loads(MCP_FILE.read_text(encoding="utf-8-sig"))
    env = dict(os.environ, BITRIX_MCP_ENDPOINT=cfg["endpoint"])
    if cfg.get("ca"):   # a corporate root the system store doesn't have
        env["NODE_EXTRA_CA_CERTS"] = cfg["ca"]
    try:
        result = subprocess.run(
            [cfg.get("node") or "node", str(HERE / "bitrix_mcp.mjs"), _mcp_sdk(cfg)],
            input=json.dumps(request), capture_output=True, encoding="utf-8", errors="replace",
            env=env, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise RuntimeError("MCP_TIMEOUT") from None
    try:
        data = json.loads(result.stdout)
    except ValueError:
        raise RuntimeError("MCP_UNAVAILABLE") from None
    if result.returncode:
        raise RuntimeError(data.get("error", "MCP_UNAVAILABLE"))
    return data


def calendar_events(first_day, last_day):
    """The owner's calendar entries from first_day to last_day (dates), in Bitrix24 REST shape."""
    if MCP_FILE.is_file():
        return _mcp({"from": str(first_day), "to": str(last_day)})
    base = _webhook()
    if not base:
        return []
    me = _call(base, "profile")
    return _call(base, "calendar.event.get", {
        "type": "user", "ownerId": me["ID"], "from": str(first_day), "to": str(last_day),
    })


def _event_times(ev):
    """UTC start/end of this occurrence.

    Recurring events come back expanded, one entry per occurrence: DATE_FROM/DATE_TO are the
    occurrence's local times in TZ_FROM, while *_TS_UTC describe the whole series (e.g. up to 2038),
    so they must not be used for matching.
    """
    fmt = "%d.%m.%Y %H:%M:%S"
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(ev.get("TZ_FROM") or "Europe/Moscow")
    except Exception:  # no tzdata on this Python: fall back to the laptop's zone
        tz = dt.datetime.now().astimezone().tzinfo
    start = dt.datetime.strptime(ev["DATE_FROM"], fmt).replace(tzinfo=tz)
    end = dt.datetime.strptime(ev["DATE_TO"], fmt).replace(tzinfo=tz)
    return start.astimezone(dt.timezone.utc), end.astimezone(dt.timezone.utc)


def find_participants(meta):
    """Return participants dict for the event overlapping the recording, or None."""
    if not configured():
        return None
    rec_start = render.meeting_start(meta).astimezone(dt.timezone.utc)
    rec_end = rec_start + dt.timedelta(seconds=meta.get("duration_seconds") or 1)
    day = rec_start.astimezone().date()
    events = calendar_events(day - dt.timedelta(days=1), day + dt.timedelta(days=1))
    best, best_overlap = None, dt.timedelta(0)
    for ev in events:
        # only real meetings the owner hasn't declined ("Обед" etc. are personal blocks)
        if not ev.get("IS_MEETING") or ev.get("MEETING_STATUS") == "N" or ev.get("DT_SKIP_TIME") == "Y":
            continue
        start, end = _event_times(ev)
        # A later appointment must not win by borrowing time before its scheduled start.
        overlap = min(end, rec_end) - max(start, rec_start)
        if overlap > best_overlap:
            best, best_overlap = ev, overlap
    if not best:
        return None
    if MCP_FILE.is_file():
        participants = _mcp({"event_id": int(best["ID"])})
    else:
        attendees = best.get("ATTENDEE_LIST") or []
        ids = [a["id"] for a in attendees]
        users = {str(u["ID"]): u for u in _call(_webhook(), "user.get", {"ID": ids})} if ids else {}
        participants = [
            {"name": f"{u.get('NAME', '')} {u.get('LAST_NAME', '')}".strip(),
             "position": u.get("WORK_POSITION") or None,
             "status": a.get("status")}   # Y = accepted, N = declined, Q = no answer
            for a in attendees if (u := users.get(str(a["id"])))
        ]
    start, end = _event_times(best)
    return {
        "source": "bitrix24",
        "event": best.get("NAME"),
        "start_utc": start.isoformat(),
        "end_utc": end.isoformat(),
        "participants": participants,
    }


def save_participants(out_dir, meta):
    info = find_participants(meta)
    if info:
        target = pathlib.Path(out_dir) / "participants.json"
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(target)
    return info


if __name__ == "__main__":
    out, meeting = map(pathlib.Path, sys.argv[1:3])
    meta = json.loads((meeting / "metadata.json").read_text(encoding="utf-8"))
    print(json.dumps(save_participants(out, meta), ensure_ascii=False, indent=1))
