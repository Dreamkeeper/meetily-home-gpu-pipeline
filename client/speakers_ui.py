"""«Назвать голоса»: name a meeting's speakers in a window, remember their voices for later meetings.

  python speakers_ui.py                  # window for the newest meeting with unnamed voices
  python speakers_ui.py "<meeting folder>"
  python speakers_ui.py pending          # list meetings with unnamed voices
  python speakers_ui.py popup "<folder>" # the small non-activating offer the watcher shows after a meeting

For every speaker the window shows how long they spoke, a few of their phrases and a ▶ button that plays
a short clip of their voice from the Meetily recording. Names come from a drop-down: the meeting's
Bitrix24 attendees (participants.json), people whose voices are already known, and you; any other name
can be typed. «Сохранить» writes speakers.json, remembers each named voice (voices.py) and re-renders
transcript.md. A voice is remembered only from at least 30 s of speech; shorter speakers are named
for this meeting only.

Everything stays on this PC: the clips are cut with ffmpeg into a temp file and played with winsound.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

import render
import voices

HERE = pathlib.Path(__file__).resolve().parent
CONFIG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
ROOT = pathlib.Path(CONFIG["output_dir"])
STATE = HERE / "state" / "state.json"
OWNER = render.OWNER
SKIP = "speakers.skip"   # «Позже» in the popup: the notes step stops waiting for names
ENROLL_MIN_S = 30          # voices.enroll ignores shorter speakers
CLIP_S = 8
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------------------------------------------------------------- data (no Tk; tested)
def _read(path, default=None):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def resolve(arg):
    """A transcripts folder from a path, a folder name under output_dir, or a recording name (watcher state key).
    The watcher passes the recording name: the notes step may rename the transcripts folder meanwhile."""
    st = (_read(STATE, {}) or {}).get(str(arg))
    if st and st.get("out_dir"):
        return pathlib.Path(st["out_dir"])
    path = pathlib.Path(arg)
    return path if path.is_absolute() else ROOT / path


def recording_name(out):
    """The Meetily recording folder name a transcripts folder came from (via the watcher state), else None."""
    out = pathlib.Path(out).resolve()
    for name, st in (_read(STATE, {}) or {}).items():
        if st.get("out_dir") and pathlib.Path(st["out_dir"]).resolve() == out:
            return name
    return None


def recording_dir(out):
    name = recording_name(out)
    folder = pathlib.Path(CONFIG["recordings_dir"]) / name if name else None
    return folder if folder and (folder / "metadata.json").exists() else None


def recording_audio(rec):
    if rec is None:
        return None
    meta = _read(rec / "metadata.json", {}) or {}
    stereo = meta.get("audio_file_stereo")
    for f in ([rec / stereo] if stereo else []) + [rec / "audio.mp4"]:
        if f.exists():
            return f
    return None


def roster(out):
    """Names to offer: you, the meeting's attendees (not those who declined), then known voices."""
    names = [OWNER]
    info = _read(pathlib.Path(out) / "participants.json", {}) or {}
    names += [p["name"] for p in info.get("participants", []) if p.get("name") and p.get("status") != "N"]
    names += sorted(voices.load())
    return list(dict.fromkeys(n for n in names if n))


def speaker_rows(out):
    """One dict per speaker, most speech first: label, minutes, sample phrases, clip, current name and why."""
    out = pathlib.Path(out)
    result = _read(out / "data.json")
    if not result:
        return []
    confirmed = _read(out / "speakers.json", {}) or {}
    matches = voices.match(result)
    owners, _ = render.owner_clusters(result)
    rows = []
    for label, spk in sorted(result["speakers"].items(), key=lambda kv: -kv[1]["speech_s"]):
        segs = [s for s in result.get("segments", []) if s["speaker"] == label and s.get("text")]
        longest = max(segs, key=lambda s: s["end"] - s["start"], default=None)
        samples = [s["text"] for s in sorted(segs, key=lambda s: -(s["end"] - s["start"]))[:3]]
        m = matches.get(label)
        if confirmed.get(label):
            name, why = confirmed[label], "подтверждено"
        elif label in owners:
            name, why = OWNER, "ваш микрофон"
        elif m and m["auto"]:
            name, why = m["name"], f"узнан по голосу ({m['score']:.2f})"
        elif m:
            name, why = "", f"похоже на {m['name']} ({m['score']:.2f})"
        else:
            name, why = "", ""
        rows.append({
            "label": label, "minutes": spk["speech_s"] / 60, "samples": samples,
            "clip": (longest["start"], min(longest["end"], longest["start"] + CLIP_S)) if longest else None,
            "name": name, "why": why, "hint": m["name"] if m and not m["auto"] else None,
            "enrollable": bool(spk.get("embedding")) and spk["speech_s"] >= ENROLL_MIN_S,
        })
    return rows


def unnamed(out):
    """Speakers worth naming: enough speech to remember the voice, and no name yet."""
    return [r for r in speaker_rows(out) if r["enrollable"] and not r["name"]]


def meetings():
    """Transcripts folders (with data.json), newest first."""
    if not ROOT.exists():
        return []
    return sorted((d for d in ROOT.iterdir() if (d / "data.json").exists()), key=lambda d: d.name, reverse=True)


def save(out, names):
    """names: {label: name}. Writes speakers.json, remembers the voices, re-renders transcript.md.
    Returns (remembered names, transcript re-rendered?)."""
    out = pathlib.Path(out)
    names = {k: v.strip() for k, v in names.items() if v and v.strip()}
    path = out / "speakers.json"
    merged = {**(_read(path, {}) or {}), **names}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    result = _read(out / "data.json")
    before = {n: len(p.get("meetings", [])) for n, p in voices.load().items()}
    after = voices.enroll(result, names, recording_name(out) or out.name)   # stable across folder renames
    remembered = sorted(n for n, p in after.items() if len(p.get("meetings", [])) > before.get(n, 0))
    rec = recording_dir(out)
    if rec is not None:
        render.main(out / "data.json", rec, out)
    return remembered, rec is not None


# ---------------------------------------------------------------- audio
_clip_file = pathlib.Path(tempfile.gettempdir()) / f"speaker-clip-{os.getpid()}.wav"


def play(audio, start, end):
    """Cut [start, end] to a temp WAV (mono 16 kHz) and play it asynchronously; returns False on failure."""
    import winsound
    stop()
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{max(0.0, start):.2f}",
                        "-t", f"{end - start:.2f}", "-i", str(audio), "-vn", "-ac", "1", "-ar", "16000", str(_clip_file)],
                       capture_output=True, creationflags=NO_WINDOW)
    if r.returncode or not _clip_file.exists():
        return False
    winsound.PlaySound(str(_clip_file), winsound.SND_FILENAME | winsound.SND_ASYNC)
    return True


def stop():
    try:
        import winsound
        winsound.PlaySound(None, 0)
    except Exception:
        pass


# ---------------------------------------------------------------- windows
def _spawn(*args):
    pyw = pathlib.Path(sys.executable).with_name("pythonw.exe")
    subprocess.Popen([str(pyw if pyw.exists() else sys.executable), str(pathlib.Path(__file__).resolve()), *map(str, args)],
                     creationflags=NO_WINDOW, cwd=str(HERE))


def show_popup(key):
    """Offer naming without taking focus, in its own process (the watcher has no Tk main thread).
    key: the recording name (watcher state key) or a transcripts folder."""
    _spawn("popup", key)


def popup(key, timeout_s=900):
    """Small always-on-top offer in the bottom-right corner. Never takes focus (WS_EX_NOACTIVATE), no taskbar
    button, closes by itself; «Назвать» opens the naming window, which is a normal window."""
    import ctypes
    import ctypes.wintypes
    import tkinter as tk
    out = resolve(key)
    count = len(unnamed(out))
    if not count:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    bg, fg, muted, accent, accent_hover, neutral = "#202020", "#ffffff", "#c8c8c8", "#0f6cbd", "#115ea3", "#3a3a3a"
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
    tk.Label(body, text="Расшифровка готова", bg=bg, fg=fg, anchor="w", font=("Segoe UI Semibold", 12)).pack(fill="x")
    voices_word = "голос" if count == 1 else ("голоса" if count < 5 else "голосов")
    tk.Label(body, text=f"{out.name}\n{count} {voices_word} без имени. Назвать и запомнить для следующих встреч?",
             bg=bg, fg=muted, anchor="w", justify="left", wraplength=px(340), font=("Segoe UI", 10)
             ).pack(fill="x", pady=(px(4), px(12)))
    row = tk.Frame(body, bg=bg)
    row.pack(fill="x")

    def name_them():
        user32.LockSetForegroundWindow(2)   # the naming window may come to the front
        root.destroy()
        _spawn(key)

    def later():
        root.destroy()
        (resolve(key) / SKIP).touch()

    style = dict(fg=fg, activeforeground=fg, relief="flat", borderwidth=0, cursor="hand2", padx=px(16), pady=px(6))
    tk.Button(row, text="Назвать", command=name_them, bg=accent, activebackground=accent_hover,
              font=("Segoe UI Semibold", 10), **style).pack(side="left")
    tk.Button(row, text="Позже", command=later, bg=neutral, activebackground="#4a4a4a",
              font=("Segoe UI", 10), **style).pack(side="left", padx=(px(8), 0))
    root.update_idletasks()
    w, h = max(root.winfo_reqwidth(), px(380)), root.winfo_reqheight()
    work = ctypes.wintypes.RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(work), 0)   # SPI_GETWORKAREA
    root.geometry(f"{w}x{h}+{work.right - w - px(16)}+{work.bottom - h - px(16)}")
    hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
    exstyle = ctypes.windll.user32.GetWindowLongW(hwnd, -20)   # GWL_EXSTYLE
    ctypes.windll.user32.SetWindowLongW(hwnd, -20, exstyle | 0x08000000 | 0x80)   # NOACTIVATE | TOOLWINDOW
    root.deiconify()
    root.after(1500, lambda: user32.LockSetForegroundWindow(2))   # LSFW_UNLOCK
    root.after(timeout_s * 1000, root.destroy)
    root.mainloop()


def clipboard_keys(root):
    """Paste into the name fields on any keyboard layout and from a right-click menu.
    Tk ties Ctrl+V, Ctrl+C, Ctrl+X and Ctrl+A to Latin key names. Match the physical key code as well,
    so the keys also work when the key arrives under another name (another layout, a remote-desktop client).
    Pasted text becomes one line: a name copied from a chat or an email often ends with a line break."""
    import tkinter as tk

    def select_all(w):
        w.select_range(0, "end")
        w.icursor("end")
        return "break"

    def paste(e):
        w = e.widget
        try:
            text = " ".join(w.clipboard_get().split())
        except tk.TclError:   # empty clipboard or not text
            return "break"
        try:
            if w.selection_present():
                w.delete("sel.first", "sel.last")
        except tk.TclError:
            pass
        w.insert("insert", text)
        return "break"

    actions = {86: "<<Paste>>", 67: "<<Copy>>", 88: "<<Cut>>"}   # V, C, X

    def ctrl_key(e):
        if e.keycode == 65:   # A
            return select_all(e.widget)
        if e.keycode in actions:
            e.widget.event_generate(actions[e.keycode])
            return "break"
        return None

    menu = tk.Menu(root, tearoff=0)
    target = {}
    for label, event in (("Вырезать", "<<Cut>>"), ("Копировать", "<<Copy>>"), ("Вставить", "<<Paste>>")):
        menu.add_command(label=label, command=lambda ev=event: target["w"].event_generate(ev))
    menu.add_separator()
    menu.add_command(label="Выделить всё", command=lambda: select_all(target["w"]))

    def context(e):
        target["w"] = e.widget
        e.widget.focus_set()
        menu.tk_popup(e.x_root, e.y_root)
        return "break"

    for cls in ("TCombobox", "TEntry"):
        root.bind_class(cls, "<<Paste>>", paste)
        root.bind_class(cls, "<Control-KeyPress>", ctrl_key, add="+")
        root.bind_class(cls, "<Button-3>", context)


def window(out):
    """The naming window (opened by the user)."""
    import ctypes
    import tkinter as tk
    from tkinter import ttk
    out = pathlib.Path(out)
    rows = speaker_rows(out)
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    root = tk.Tk()
    root.title(f"Назвать голоса — {out.name}")
    clipboard_keys(root)
    scale = root.winfo_fpixels("1i") / 96

    def px(v):
        return int(v * scale)

    style = ttk.Style(root)
    style.configure("Head.TLabel", font=("Segoe UI Semibold", 11))
    style.configure("Muted.TLabel", foreground="#5f5f5f", font=("Segoe UI", 9))
    style.configure("Quote.TLabel", font=("Segoe UI", 10, "italic"))
    audio = recording_audio(recording_dir(out))
    names = roster(out)

    head = ttk.Frame(root, padding=(px(16), px(12), px(16), px(4)))
    head.pack(fill="x")
    ttk.Label(head, text=out.name, style="Head.TLabel").pack(anchor="w")
    note = "Выберите имя из списка, впишите или вставьте своё (Ctrl+V или правая кнопка мыши). Голос запоминается, если человек говорил хотя бы 30 секунд."
    if (out / "notes.md").exists():
        note += " Протокол уже готов: новые имена попадут в расшифровку и в следующие встречи."
    if audio is None:
        note += " Запись Meetily не найдена, прослушать нельзя."
    ttk.Label(head, text=note, style="Muted.TLabel", wraplength=px(620), justify="left").pack(anchor="w", pady=(px(2), 0))

    canvas = tk.Canvas(root, highlightthickness=0, height=min(px(540), px(130) * max(1, len(rows))))
    scroll = ttk.Scrollbar(root, orient="vertical", command=canvas.yview)
    body = ttk.Frame(canvas, padding=(px(16), px(4)))
    body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.create_window((0, 0), window=body, anchor="nw")
    canvas.configure(yscrollcommand=scroll.set)
    canvas.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")
    canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

    fields = {}
    for i, r in enumerate(rows):
        card = ttk.Frame(body, padding=(0, px(8)))
        card.grid(row=i, column=0, sticky="ew")
        top = ttk.Frame(card)
        top.pack(fill="x")
        label = r["label"].replace("SPEAKER_", "Спикер ")
        ttk.Label(top, text=f"{label} · {r['minutes']:.1f} мин", style="Head.TLabel").pack(side="left")
        if r["why"]:
            ttk.Label(top, text=f"  {r['why']}", style="Muted.TLabel").pack(side="left")
        if not r["enrollable"]:
            ttk.Label(top, text="  мало речи: имя только для этой встречи", style="Muted.TLabel").pack(side="left")
        for text in r["samples"]:
            short = text if len(text) <= 160 else text[:157] + "…"
            ttk.Label(card, text=f"«{short}»", style="Quote.TLabel", wraplength=px(600), justify="left"
                      ).pack(anchor="w", pady=(px(2), 0))
        line = ttk.Frame(card)
        line.pack(fill="x", pady=(px(6), 0))
        var = tk.StringVar(value=r["name"])
        box = ttk.Combobox(line, textvariable=var, values=names, width=36)
        if r["hint"] and not r["name"]:
            box.set("")
            box.configure(values=[r["hint"]] + [n for n in names if n != r["hint"]])
        box.pack(side="left")
        if audio is not None and r["clip"]:
            ttk.Button(line, text="▶ Послушать", command=lambda c=r["clip"]: play(audio, *c)).pack(side="left", padx=(px(8), 0))
        fields[r["label"]] = var
        ttk.Separator(body).grid(row=i, column=0, sticky="sew")

    foot = ttk.Frame(root, padding=(px(16), px(10)))
    foot.pack(side="bottom", fill="x", before=canvas)
    status = ttk.Label(foot, text="", style="Muted.TLabel")
    status.pack(side="left")

    def on_save():
        stop()
        try:
            remembered, rendered = save(out, {label: var.get() for label, var in fields.items()})
        except Exception as exc:   # show it; nothing is lost, the window stays open
            status.configure(text=f"Не сохранилось: {type(exc).__name__}: {exc}")
            return
        msg = "Сохранено." + (f" Голоса запомнены: {', '.join(remembered)}." if remembered else "")
        msg += "" if rendered else " Расшифровка обновится при следующей обработке."
        status.configure(text=msg)
        root.after(2500, root.destroy)

    def on_close():
        stop()
        root.destroy()

    ttk.Button(foot, text="Отмена", command=on_close).pack(side="right")
    ttk.Button(foot, text="Сохранить", command=on_save).pack(side="right", padx=(0, px(8)))
    root.protocol("WM_DELETE_WINDOW", on_close)
    if not rows:
        status.configure(text="В этой встрече нет данных о спикерах (data.json).")
    root.minsize(px(560), px(240))
    root.mainloop()
    _clip_file.unlink(missing_ok=True)


def main(argv):
    if argv[:1] == ["pending"]:
        for d in meetings():
            n = len(unnamed(d))
            if n:
                print(f"{n}  {d.name}")
        return
    if argv[:1] == ["popup"]:
        popup(argv[1])
        return
    if argv:
        out = resolve(argv[0])
    else:
        out = next((d for d in meetings() if unnamed(d)), None) or next(iter(meetings()), None)
        if out is None:
            print("no transcribed meetings yet")
            return
    window(out)


if __name__ == "__main__":
    main(sys.argv[1:])
