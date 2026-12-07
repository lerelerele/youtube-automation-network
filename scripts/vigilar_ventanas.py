"""Vigila durante N minutos qué procesos nacen y qué ventanas de consola visibles aparecen (EERS-35/36, 06-12-2026).

    .venv\Scripts\python.exe scripts\vigilar_ventanas.py --minutos 5 --salida data\logs\ventanas.jsonl
    .venv\Scripts\python.exe scripts\vigilar_ventanas.py --resumen data\logs\ventanas.jsonl

Solo lee (toolhelp + EnumWindows); no toca ningún proceso. Cada línea JSON: {"ev": "proc"|"win", ...} con la cadena de padres.
Una consola con CREATE_NO_WINDOW tiene conhost pero ninguna ventana visible: lo que cuenta es "win" abierta.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import sys
import time
from ctypes import wintypes
from pathlib import Path

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
u32 = ctypes.WinDLL("user32", use_last_error=True)
nt = ctypes.WinDLL("ntdll")
TH32CS_SNAPPROCESS = 2
CONSOLE_CLASSES = ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS", "PseudoConsoleWindow")


class PE(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260)]


def snapshot() -> dict[int, tuple[int, str]]:
    h = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    out = {}
    e = PE()
    e.dwSize = ctypes.sizeof(PE)
    ok = k32.Process32FirstW(h, ctypes.byref(e))
    while ok:
        out[e.th32ProcessID] = (e.th32ParentProcessID, e.szExeFile)
        ok = k32.Process32NextW(h, ctypes.byref(e))
    k32.CloseHandle(h)
    return out


def cmdline(pid: int) -> str:
    """Command line from the PEB (64-bit processes); '' if it cannot be read."""
    try:
        h = k32.OpenProcess(0x0410, False, pid)           # QUERY_INFORMATION | VM_READ
        if not h:
            return ""
        try:
            pbi = (ctypes.c_void_p * 6)()
            if nt.NtQueryInformationProcess(h, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), None) != 0:
                return ""
            peb = pbi[1]
            buf = ctypes.c_void_p()
            n = ctypes.c_size_t()
            k32.ReadProcessMemory(h, ctypes.c_void_p(peb + 0x20), ctypes.byref(buf), 8, ctypes.byref(n))
            us = (ctypes.c_byte * 16)()
            k32.ReadProcessMemory(h, ctypes.c_void_p(buf.value + 0x70), us, 16, ctypes.byref(n))
            length = int.from_bytes(bytes(us[0:2]), "little")
            addr = int.from_bytes(bytes(us[8:16]), "little")
            if not length or length > 4000:
                return ""
            data = ctypes.create_string_buffer(length)
            k32.ReadProcessMemory(h, ctypes.c_void_p(addr), data, length, ctypes.byref(n))
            return data.raw.decode("utf-16-le", "replace")
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return ""


def visible_console_windows() -> dict[int, dict]:
    found: dict[int, dict] = {}
    cb = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _):
        if not u32.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(256)
        u32.GetClassNameW(hwnd, cls, 256)
        if cls.value in CONSOLE_CLASSES:
            pid = wintypes.DWORD()
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            title = ctypes.create_unicode_buffer(200)
            u32.GetWindowTextW(hwnd, title, 200)
            found[int(hwnd or 0)] = {"cls": cls.value, "pid": pid.value, "title": title.value[:80]}
        return True

    u32.EnumWindows(cb(each), 0)
    return found


def chain(procs: dict, pid: int, names: dict, depth: int = 8) -> list[str]:
    out = []
    while pid and depth:
        ppid, name = procs.get(pid) or names.get(pid) or (0, "?")
        out.append(f"{name}:{pid}")
        pid, depth = ppid, depth - 1
    return out


def watch(minutes: float, out: Path, interval: float = 0.12) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    end = time.time() + minutes * 60
    seen = snapshot()
    names = dict(seen)
    open_w: dict[int, dict] = {}
    with out.open("a", encoding="utf-8") as fh:
        def emit(**kw):
            kw["t"] = time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"
            fh.write(json.dumps(kw, ensure_ascii=False) + "\n")
            fh.flush()
        emit(ev="inicio", minutos=minutes, procesos=len(seen))
        while time.time() < end:
            now = snapshot()
            for pid, (ppid, name) in now.items():
                if pid not in seen:
                    names[pid] = (ppid, name)
                    emit(ev="proc", pid=pid, ppid=ppid, name=name, cmd=cmdline(pid)[:240], cadena=chain(now, ppid, names))
            seen = now
            wins = visible_console_windows()
            for hw, w in wins.items():
                if hw not in open_w:
                    open_w[hw] = {**w, "t0": time.time()}
                    emit(ev="win", estado="abre", hwnd=hw, **w, cadena=chain(now, w["pid"], names))
            for hw in list(open_w):
                if hw not in wins:
                    w = open_w.pop(hw)
                    emit(ev="win", estado="cierra", hwnd=hw, cls=w["cls"], pid=w["pid"], segundos=round(time.time() - w["t0"], 2))
            time.sleep(interval)
        for hw, w in open_w.items():
            emit(ev="win", estado="sigue abierta", hwnd=hw, cls=w["cls"], pid=w["pid"], title=w["title"],
                 cadena=chain(snapshot(), w["pid"], names))
        emit(ev="fin")


def summary(path: Path) -> None:
    evs = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    procs = [e for e in evs if e["ev"] == "proc"]
    wins = [e for e in evs if e["ev"] == "win"]
    from collections import Counter
    print("procesos nuevos:", len(procs), dict(Counter(e["name"] for e in procs).most_common(15)))
    print("ventanas de consola visibles abiertas:", sum(1 for e in wins if e["estado"] in ("abre", "sigue abierta")))
    for e in wins:
        if e["estado"] in ("abre", "sigue abierta"):
            print(" ", e["t"], e["estado"], e["cls"], "pid", e["pid"], e.get("title", ""), " < ".join(e.get("cadena") or []))
    for e in wins:
        if e["estado"] == "cierra":
            print(" ", e["t"], "cierra", e["pid"], f"tras {e['segundos']} s")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutos", type=float, default=5)
    ap.add_argument("--salida", default=r"data\logs\ventanas.jsonl")
    ap.add_argument("--resumen")
    a = ap.parse_args()
    if a.resumen:
        summary(Path(a.resumen))
    else:
        watch(a.minutos, Path(a.salida))
