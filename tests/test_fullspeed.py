import os
import subprocess
import sys

import pytest


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_this_process_and_its_children_are_not_throttled():
    import ctypes
    from yan import winenv

    def state(handle):
        k = ctypes.WinDLL("kernel32")
        s = (ctypes.c_ulong * 3)(1, 0, 0)
        assert k.GetProcessInformation(ctypes.c_void_p(handle), 4, ctypes.byref(s), ctypes.sizeof(s))
        return s[1] & 1, s[2] & 1
    p = winenv._FullSpeedPopen([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        assert state(int(p._handle)) == (1, 0)
    finally:
        p.kill()
        p.wait()
    assert winenv.full_speed()
    k = ctypes.WinDLL("kernel32")
    k.GetCurrentProcess.restype = ctypes.c_void_p
    assert state(k.GetCurrentProcess()) == (1, 0)


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_worker_asks_for_full_speed():
    out = subprocess.run([sys.executable, "-c", "import sys,ctypes; sys.path.insert(0,'.'); import yan.production.tts.tts_worker as w; w.full_speed();"
                          "k=ctypes.WinDLL('kernel32'); k.GetCurrentProcess.restype=ctypes.c_void_p; s=(ctypes.c_ulong*3)(1,0,0);"
                          "k.GetProcessInformation(ctypes.c_void_p(k.GetCurrentProcess()),4,ctypes.byref(s),12); print(s[1]&1, s[2]&1)"],
                         capture_output=True, text=True, cwd=os.getcwd())
    assert out.stdout.split() == ["1", "0"], out.stderr
