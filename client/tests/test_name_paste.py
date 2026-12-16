"""Paste into the naming window's name field: Ctrl+V on a Russian and an English layout, Shift+Insert,
the right-click menu, Ctrl+A. Keys are posted to a hidden window with the layout switched for this thread only;
the system clipboard is never read or written (clipboard_get is replaced by a fake), and focus must not move.
  python client\\tests\\test_name_paste.py"""
import pathlib, subprocess, sys
CLIENT = pathlib.Path(__file__).resolve().parents[1]
if len(sys.argv) == 1:
    rc = [subprocess.run([sys.executable, __file__, lay], timeout=120).returncode for lay in ("ru", "en")]
    sys.exit(max(rc))
LAYOUT = sys.argv[1]
import ctypes, tkinter as tk
from tkinter import ttk
u = ctypes.windll.user32
fg0 = u.GetForegroundWindow()
u.LockSetForegroundWindow(1)
u.ActivateKeyboardLayout(u.LoadKeyboardLayoutW("00000419" if LAYOUT == "ru" else "00000409", 0), 0)
tk.Misc.clipboard_get = lambda self, **kw: "Матвей Хватов\r\n"
tk.Misc.clipboard_clear = tk.Misc.clipboard_append = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("clipboard write"))
import ast, types
src = open(CLIENT / "speakers_ui.py", encoding="utf-8").read()
fn = next(n for n in ast.parse(src).body if getattr(n, "name", "") == "clipboard_keys")
speakers_ui = types.SimpleNamespace(); ns = {}
exec(compile(ast.Module([fn], []), "speakers_ui.py", "exec"), ns); speakers_ui.clipboard_keys = ns["clipboard_keys"]
tk.Menu.tk_popup = lambda self, *a: setattr(tk.Menu, "posted", True)   # the real popup runs a modal menu loop
root = tk.Tk(); root.geometry("+-3000+-3000")
speakers_ui.clipboard_keys(root)
box = ttk.Combobox(root, values=["a"]); box.pack(); root.update(); box.focus_set(); root.update()
hwnd, st = box.winfo_id(), (ctypes.c_ubyte * 256)()
def key(vk, mod=0x11):
    u.GetKeyboardState(st); st[mod] = 0x80; u.SetKeyboardState(st)
    u.PostMessageW(hwnd, 0x100, vk, 1); u.PostMessageW(hwnd, 0x101, vk, 0xC0000001)
    root.update(); root.after(50); root.update()
    st[mod] = 0; u.SetKeyboardState(st)
res = {}
box.delete(0, "end"); key(0x56); res["ctrl_v"] = box.get()
box.delete(0, "end"); box.insert(0, "Ив"); key(0x56); res["ctrl_v_after_text"] = box.get()
key(0x41); res["ctrl_a_selects"] = box.selection_present()
key(0x56); res["ctrl_v_replaces_selection"] = box.get()
box.delete(0, "end"); key(0x2D, 0x10); res["shift_insert"] = box.get()
box.delete(0, "end"); box.event_generate("<Button-3>", x=5, y=5); root.update()
menu = [w for w in root.winfo_children() if isinstance(w, tk.Menu)][0]
assert getattr(tk.Menu, "posted", False); menu.invoke(menu.index("Вставить")); root.update(); res["menu_paste"] = box.get()
box.delete(0, "end"); box.insert(0, "abc"); key(0x5A); res["other_ctrl_key_ignored"] = box.get()
root.destroy()
u.LockSetForegroundWindow(2)
res["focus_unchanged"] = u.GetForegroundWindow() == fg0
want = {"ctrl_v": "Матвей Хватов", "ctrl_v_after_text": "ИвМатвей Хватов", "ctrl_a_selects": True,
        "ctrl_v_replaces_selection": "Матвей Хватов", "shift_insert": "Матвей Хватов", "menu_paste": "Матвей Хватов",
        "other_ctrl_key_ignored": "abc", "focus_unchanged": True}
bad = {k: v for k, v in res.items() if v != want[k]}
print(LAYOUT, "PASS" if not bad else f"FAIL {bad}")
sys.exit(1 if bad else 0)
