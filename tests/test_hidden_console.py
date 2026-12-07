"""CREATE_NO_WINDOW + SW_HIDE applied to every Windows child of a YAN process."""
import os
import subprocess
import sys

import pytest

from yan import winenv


def test_hidden_popen_kwargs_are_a_no_op_off_windows(monkeypatch):
    monkeypatch.setattr(winenv.os, "name", "posix")
    raw = {"creationflags": 8}
    assert winenv.hidden_popen_kwargs(raw) is raw


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_hidden_popen_kwargs_or_flags_and_hide_startupinfo():
    k = winenv.hidden_popen_kwargs({})
    assert k["creationflags"] & winenv.CREATE_NO_WINDOW
    assert k["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW
    assert k["startupinfo"].wShowWindow == winenv.SW_HIDE

    k = winenv.hidden_popen_kwargs({"creationflags": 0x00000008})  # DETACHED_PROCESS
    assert k["creationflags"] & winenv.CREATE_NO_WINDOW
    assert k["creationflags"] & 0x00000008

    si = subprocess.STARTUPINFO()
    si.dwFlags = subprocess.STARTF_USESTDHANDLES
    k = winenv.hidden_popen_kwargs({"startupinfo": si, "creationflags": 0})
    assert k["startupinfo"] is not si
    assert k["startupinfo"].dwFlags & subprocess.STARTF_USESTDHANDLES
    assert k["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW
    assert k["startupinfo"].wShowWindow == winenv.SW_HIDE


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_setup_patches_popen_and_child_has_no_console():
    winenv.setup()
    assert subprocess.Popen is winenv._FullSpeedPopen
    code = "import ctypes; print(ctypes.windll.kernel32.GetConsoleWindow())"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "0", r.stdout
