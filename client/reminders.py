"""Recording reminders when a call starts, with a one-click "Записать" button.

  python reminders.py register          # register the meetily-record: link handler (current user, no admin)
  python reminders.py test ["Название"] # show a reminder now
  python reminders.py test-stop          # show the end-of-call 'stop recording?' reminder
  python reminders.py call              # is a call app using the mic right now, and which calendar event is on
  python reminders.py upcoming          # list today's Bitrix24 meetings and whether each would get a reminder
  python reminders.py start "<meetily-record:...>"   # used by the link handler

The watcher polls active_call() every few seconds. When a call app from reminder_rules.json
(`call_apps`, default Zoom) starts using the microphone and Meetily isn't recording, on_call_start()
shows a reminder. This also covers ad-hoc calls that aren't in the calendar. A Bitrix24 meeting running
at that moment names the recording; its name is checked against `skip_name_contains`.
"""
import datetime as dt
import json
import pathlib
import subprocess
import sys
import threading
import time
import urllib.parse
import winreg

import requests

import audio_sessions
import bitrix
import gpu

HERE = pathlib.Path(__file__).resolve().parent
_rules_file = HERE / "reminder_rules.json"
RULES = json.loads(_rules_file.read_text(encoding="utf-8")) if _rules_file.exists() else {}  # no file: remind for all
CONFIG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
MEETILY = pathlib.Path.home() / "AppData" / "Local" / "meetily" / "meetily.exe"
PROTOCOL = "meetily-record"
CACHE_S = 600
_cache = {"at": 0.0, "events": []}
CALL_APPS = [a.lower() for a in RULES.get("call_apps", ["Zoom.exe"])]
APP_LABELS = {"zoom.exe": "Zoom", "telegram.exe": "Telegram", "weixin.exe": "WeChat", "ms-teams.exe": "Teams"}
# Windows' privacy bookkeeping: per desktop app, LastUsedTimeStop == 0 while it holds the microphone
MIC_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone\NonPackaged"
EVENT_SLACK = dt.timedelta(minutes=15)   # calls often start a bit before the calendar slot


def todays_meetings():
    """Accepted Bitrix24 meetings of today as (id, name, start_local, end_local), cached for 10 min."""
    if time.time() - _cache["at"] < CACHE_S:
        return _cache["events"]
    today = dt.date.today()
    events = []
    for ev in bitrix.calendar_events(today, today):
        if not ev.get("IS_MEETING") or ev.get("MEETING_STATUS") == "N" or ev.get("DT_SKIP_TIME") == "Y":
            continue
        start, end = (t.astimezone() for t in bitrix._event_times(ev))
        if start.date() == today:
            events.append((str(ev["ID"]), ev["NAME"], start, end))
    _cache.update(at=time.time(), events=events)
    return events


def skipped(name):
    low = name.lower()
    return any(p.lower() in low for p in RULES.get("skip_name_contains", []))


def meetily_recording():
    """True while Meetily records: it holds an active microphone capture session.

    A folder whose metadata still says "recording" is not enough: an aborted start leaves such a folder
    behind with no audio (2026-10-23 11:08:34), which made the reminders think Meetily was recording.
    Without audio-session data, fall back to "recording" metadata plus checkpoint files written in the
    last two minutes (Meetily writes one every 30 s)."""
    try:
        return "meetily.exe" in audio_sessions.capturing_apps()
    except OSError:
        pass
    root = pathlib.Path(CONFIG["recordings_dir"])
    folders = sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime, reverse=True)
    for d in folders[:2]:
        try:
            meta = json.loads((d / "metadata.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if meta.get("status") != "recording":
            continue
        written = [f.stat().st_mtime for sub in (".checkpoints", ".checkpoints_stereo") if (d / sub).is_dir()
                   for f in (d / sub).iterdir()]
        if written and time.time() - max(written) < 120:
            return True
    return False


def apps_using_mic():
    """Lower-case exe names of desktop apps that hold the microphone right now."""
    apps = set()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, MIC_KEY) as root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            sub = winreg.EnumKey(root, i)   # e.g. "C:#Program Files#Zoom#bin#Zoom.exe"
            try:
                with winreg.OpenKey(root, sub) as k:
                    start = winreg.QueryValueEx(k, "LastUsedTimeStart")[0]
                    stop = winreg.QueryValueEx(k, "LastUsedTimeStop")[0]
            except OSError:
                continue
            if start and stop == 0:
                apps.add(sub.rsplit("#", 1)[-1].lower())
    return apps


def _running(exe):
    out = subprocess.run(["tasklist", "/fi", f"imagename eq {exe}", "/nh"], capture_output=True, text=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    return exe.lower() in out.lower()


def active_call():
    """Call app (exe name) currently using the microphone, or None.

    Primary signal: an active capture session in Windows' audio stack (audio_sessions). Since 2026-10-23
    Windows no longer updates the registry bookkeeping (ConsentStore, now PersistedInDatabase=1), which
    is kept only as a fallback. The process check guards against a stale registry entry left by an app
    that crashed mid-call."""
    using = set()
    try:
        using |= audio_sessions.capturing_apps()
    except OSError:
        pass
    try:
        using |= apps_using_mic()
    except OSError:
        pass
    for app in CALL_APPS:
        if app in using and _running(app):
            return app
    return None


def current_event():
    """Name of the accepted Bitrix24 meeting running now (or starting within EVENT_SLACK), else None."""
    now = dt.datetime.now().astimezone()
    for _, name, start, end in todays_meetings():
        if start - EVENT_SLACK <= now <= end:
            return name
    return None


def on_call_start(app):
    """Reminder for a call that just started; returns what was shown, or None."""
    if meetily_recording():
        return None
    try:
        name = current_event()
    except Exception:   # calendar unavailable: still remind, just without a name
        name = None
    if name and skipped(name):
        return None
    prewarm()
    show(name, APP_LABELS.get(app, app))
    return name or APP_LABELS.get(app, app)


def on_call_end(app):
    """Reminder to stop Meetily when the call is over but it is still recording; True if shown."""
    if not meetily_recording():
        return False
    show(None, APP_LABELS.get(app, app), mode="stop")
    return True


def stop_recording():
    """Ask the running Meetily to stop and save the recording (fork's --stop-recording)."""
    subprocess.Popen([str(MEETILY), "--stop-recording"])


def show(name, app="Zoom", mode="start"):
    """Open the reminder window in its own process (Tk needs a main thread; the watcher's are busy).
    mode "start": the call began, offer to record; mode "stop": the call ended, offer to stop."""
    pyw = pathlib.Path(sys.executable).with_name("pythonw.exe")
    subprocess.Popen([str(pyw), str(pathlib.Path(__file__).resolve()), "popup", name or "", app, mode],
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def popup(name, app, timeout_s=300, mode="start"):
    """Always-on-top reminder window in the bottom-right corner.

    Not a Windows toast: Do Not Disturb sends toasts straight to the notification center. The window
    never takes focus (WS_EX_NOACTIVATE), so typing in the call app isn't interrupted, and it has no
    taskbar button (WS_EX_TOOLWINDOW). Closes by itself after timeout_s.
    """
    import ctypes
    import ctypes.wintypes
    import tkinter as tk
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)   # sharp text on scaled displays
    except (AttributeError, OSError):
        pass
    bg, fg, muted, accent, accent_hover, neutral = "#202020", "#ffffff", "#c8c8c8", "#c42b1c", "#a32316", "#3a3a3a"
    # Tk activates its hidden top-level window while starting up, which would pull keyboard focus away from the
    # call app whenever this process may take the foreground. Keep SetForegroundWindow locked until the window is up.
    user32 = ctypes.windll.user32
    user32.LockSetForegroundWindow(1)   # LSFW_LOCK
    root = tk.Tk()
    root.withdraw()
    scale = root.winfo_fpixels("1i") / 96

    def px(v):
        return int(v * scale)

    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(bg=bg, highlightthickness=1, highlightbackground="#4a4a4a")
    body = tk.Frame(root, bg=bg, padx=px(18), pady=px(14))
    body.pack(fill="both", expand=True)
    if mode == "stop":
        title, text = f"■ Звонок в {app} закончился", "Meetily всё ещё записывает. Остановить запись?"
    else:
        title = f"● Звонок в {app} начался"
        text = f"«{name}» — записать в Meetily?" if name else "Записать в Meetily?"
    tk.Label(body, text=title, bg=bg, fg=fg, anchor="w", font=("Segoe UI Semibold", 12)).pack(fill="x")
    tk.Label(body, text=text, bg=bg, fg=muted, anchor="w", justify="left", wraplength=px(340),
             font=("Segoe UI", 10)).pack(fill="x", pady=(px(4), px(12)))
    row = tk.Frame(body, bg=bg)
    row.pack(fill="x")

    def record():
        root.destroy()
        start_from_link(f"{PROTOCOL}:{urllib.parse.quote(name or '')}")

    def stop():
        root.destroy()
        stop_recording()

    style = dict(fg=fg, activeforeground=fg, relief="flat", borderwidth=0, cursor="hand2", padx=px(16), pady=px(6))
    main_text, main_action, other_text = (("Остановить запись", stop, "Продолжить") if mode == "stop"
                                          else ("Записать", record, "Не надо"))
    tk.Button(row, text=main_text, command=main_action, bg=accent, activebackground=accent_hover,
              font=("Segoe UI Semibold", 10), **style).pack(side="left")
    tk.Button(row, text=other_text, command=root.destroy, bg=neutral, activebackground="#4a4a4a",
              font=("Segoe UI", 10), **style).pack(side="left", padx=(px(8), 0))

    root.update_idletasks()
    w, h = max(root.winfo_reqwidth(), px(380)), root.winfo_reqheight()
    work = ctypes.wintypes.RECT()   # desktop minus the taskbar
    ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(work), 0)   # SPI_GETWORKAREA
    root.geometry(f"{w}x{h}+{work.right - w - px(16)}+{work.bottom - h - px(16)}")
    hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
    exstyle = ctypes.windll.user32.GetWindowLongW(hwnd, -20)   # GWL_EXSTYLE
    ctypes.windll.user32.SetWindowLongW(hwnd, -20, exstyle | 0x08000000 | 0x80)   # NOACTIVATE | TOOLWINDOW
    root.deiconify()
    root.after(1500, lambda: user32.LockSetForegroundWindow(2))   # LSFW_UNLOCK
    root.after(timeout_s * 1000, root.destroy)
    root.mainloop()


def prewarm():
    """Start loading Whisper on the GPU box (it is unloaded when idle so the GPU stays free for other
    use); a cold load takes up to a minute, and Meetily queues live segments meanwhile."""
    def run():
        try:
            requests.post(f"{gpu.BASE}/v1/live/warmup", timeout=180)
        except requests.RequestException:
            pass  # GPU box offline: Meetily falls back to local Parakeet
    threading.Thread(target=run, name="prewarm", daemon=True).start()


def start_from_link(link):
    """Handle meetily-record:<title>: start Meetily if needed, then ask it to record."""
    title = urllib.parse.unquote(link.split(":", 1)[1]).strip() if ":" in link else ""
    running = subprocess.run(["tasklist", "/fi", "imagename eq meetily.exe"], capture_output=True, text=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    if "meetily.exe" not in running.lower():
        subprocess.Popen([str(MEETILY)])
        time.sleep(10)  # let the window and frontend come up before the start request
    args = [str(MEETILY), "--start-recording"] + ([f"--meeting-name={title}"] if title else [])
    subprocess.Popen(args)


def register():
    """meetily-record: links -> this script (HKCU, current user only)."""
    import winreg
    pyw = pathlib.Path(sys.executable).with_name("pythonw.exe")
    command = f'"{pyw}" "{pathlib.Path(__file__).resolve()}" start "%1"'
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{PROTOCOL}") as key:
        winreg.SetValueEx(key, None, 0, winreg.REG_SZ, "URL:Meetily record")
        winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{PROTOCOL}\shell\open\command") as key:
        winreg.SetValueEx(key, None, 0, winreg.REG_SZ, command)
    print("registered:", command)


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "register":
        register()
    elif cmd == "test":
        show(sys.argv[2] if len(sys.argv) > 2 else "Тестовая встреча")
    elif cmd == "popup":
        popup(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "Zoom", mode=sys.argv[4] if len(sys.argv) > 4 else "start")
    elif cmd == "test-stop":
        show(None, "Zoom", mode="stop")
    elif cmd == "call":
        print("call app using the mic:", active_call(), "| calendar event now:", current_event())
    elif cmd == "upcoming":
        for ev_id, name, start, end in todays_meetings():
            print(f"{start:%H:%M}-{end:%H:%M}  {'skip  ' if skipped(name) else 'remind'}  {name}")
    elif cmd == "start":
        start_from_link(sys.argv[2])
