"""Process setup shared by every entry point (CLI, scripts)."""
from __future__ import annotations

import os
import subprocess
import sys

# Hide the brief console Windows allocates when a windowless parent (pythonw, a
# hidden scheduled task, Grok Bot) starts a console exe such as ffmpeg.
CREATE_NO_WINDOW = 0x08000000
SW_HIDE = 0


def utf8_console() -> None:
    """The Windows console defaults to cp1252: a live topic with an emoji or CJK character would crash a print."""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def user_env_from_registry() -> None:
    """Keys saved with `setx` (ELEVENLABS_API_KEY, PEXELS_API_KEY...) only reach processes started after the
    setx, from Explorer. A factory launched from an older shell would silently lose them (and fall back to
    another voice), so on Windows fill in any user variable this process is missing."""
    if os.name != "nt":
        return
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            i = 0
            while True:
                try:
                    name, value, kind = winreg.EnumValue(k, i)
                except OSError:
                    break
                i += 1
                if name.upper() in ("PATH", "TEMP", "TMP") or name in os.environ or not isinstance(value, str):
                    continue
                os.environ[name] = os.path.expandvars(value) if kind == winreg.REG_EXPAND_SZ else value
    except OSError:
        pass


def full_speed(handle: int | None = None) -> bool:
    """Windows 11 moves windowless processes to the slow efficiency cores once nobody is at the PC: the voice took
    40 s per second of audio instead of 2 (24-11-2026). Asks for normal speed, for this process or the one in `handle`."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        class State(ctypes.Structure):
            _fields_ = [("Version", ctypes.c_ulong), ("ControlMask", ctypes.c_ulong), ("StateMask", ctypes.c_ulong)]
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetCurrentProcess.restype = ctypes.c_void_p
        s = State(1, 1, 0)                      # version 1, EXECUTION_SPEED controlled by us, throttling off
        h = ctypes.c_void_p(int(handle) if handle is not None else k.GetCurrentProcess())
        return bool(k.SetProcessInformation(h, 4, ctypes.byref(s), ctypes.sizeof(s)))    # 4 = ProcessPowerThrottling
    except Exception:  # noqa: BLE001 - only speed is at stake
        return False


def hidden_popen_kwargs(kwargs: dict) -> dict:
    """On Windows, add CREATE_NO_WINDOW and STARTUPINFO SW_HIDE without dropping flags the caller already set."""
    if os.name != "nt":
        return kwargs
    out = dict(kwargs)
    out["creationflags"] = int(out.get("creationflags") or 0) | CREATE_NO_WINDOW
    existing = out.get("startupinfo")
    si = subprocess.STARTUPINFO()
    if existing is not None:
        si.dwFlags = existing.dwFlags
        si.wShowWindow = existing.wShowWindow
        for attr in ("hStdin", "hStdout", "hStderr", "lpAttributeList"):
            val = getattr(existing, attr, None)
            if val:
                setattr(si, attr, val)
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = SW_HIDE
    out["startupinfo"] = si
    return out


class _FullSpeedPopen(subprocess.Popen):
    """ffmpeg and the other children do not inherit the setting. Also hide their consoles on Windows."""

    def __init__(self, *a, **k):
        if os.name == "nt":
            k = hidden_popen_kwargs(k)
        super().__init__(*a, **k)
        h = getattr(self, "_handle", None)
        if h:
            full_speed(int(h))


_applied = False


def setup() -> None:
    global _applied
    utf8_console()
    user_env_from_registry()
    if os.name == "nt":
        full_speed()
        if not _applied:
            subprocess.Popen = _FullSpeedPopen
            _applied = True
