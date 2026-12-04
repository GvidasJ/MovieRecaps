"""Premiere's message boxes read and answered through Windows' own calls (4 Dec 2026). No screen pictures, no
clicks on the screen: the texts of a message window's controls are read (WM_GETTEXT) and its button pressed
(BM_CLICK). Used by the Premiere build so a message (for example "File Import Failure") never blocks the queue: its
words go into the build's log and the row."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt

user32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None
WM_GETTEXT, WM_GETTEXTLENGTH, BM_CLICK, WM_CLOSE = 0x000D, 0x000E, 0x00F5, 0x0010
_ENUM = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def _text(h) -> str:
    n = user32.SendMessageW(h, WM_GETTEXTLENGTH, 0, 0)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.SendMessageW(h, WM_GETTEXT, n + 1, buf)
    return buf.value


def _class(h) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(h, buf, 256)
    return buf.value


def windows(pid: int) -> list[int]:
    out = []

    def cb(h, _l):
        p = wt.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(h):
            out.append(h)
        return True
    user32.EnumWindows(_ENUM(cb), 0)
    return out


def children(h) -> list[tuple[int, str, str]]:
    out = []

    def cb(c, _l):
        out.append((c, _class(c), _text(c)))
        return True
    user32.EnumChildWindows(h, _ENUM(cb), 0)
    return out


def messages(pid: int, main_hwnd: int = 0) -> list[dict]:
    """Every visible top window of Premiere but its main one: title, the texts inside, the buttons."""
    out = []
    for h in windows(pid):
        if h == main_hwnd:
            continue
        title = _text(h)
        kids = children(h)
        out.append({"hwnd": h, "title": title, "texts": [t for _h, c, t in kids if t and c != "Button"],
                    "buttons": [(k, t) for k, c, t in kids if c == "Button" and t]})
    return out


def answer(msg: dict, prefer=("OK", "&OK", "Close", "Yes", "&Yes", "Continue")) -> bool:
    """Press the message's OK-like button (else close it)."""
    for want in prefer:
        for h, t in msg["buttons"]:
            if t.replace("&", "") == want.replace("&", ""):
                user32.SendMessageW(h, BM_CLICK, 0, 0)
                return True
    user32.PostMessageW(msg["hwnd"], WM_CLOSE, 0, 0)
    return False
