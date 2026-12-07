"""Arranca ComfyUI sin ventana (tarea YAN-comfyui: pythonw este script)."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

DEFAULT_DIR = Path(os.environ.get("COMFYUI_DIR", r"C:\Users\TU_USUARIO\ComfyUI"))


def main(comfy: Path = DEFAULT_DIR) -> int:
    log_dir = comfy / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - 30 * 86400
    for p in log_dir.glob("comfyui-*.log"):
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
        except OSError:
            pass
    log = log_dir / f"comfyui-{datetime.now():%Y%m%d}.log"
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with log.open("a", encoding="utf-8") as fh:
        fh.write(f"==== {stamp} arranque ComfyUI ====\n")
    py = comfy / ".venv" / "Scripts" / "python.exe"
    if not py.exists():
        py = Path(sys.executable)
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    try:
        from yan.winenv import setup
        setup()
    except Exception:  # noqa: BLE001 - still launch ComfyUI if YAN import fails
        pass
    flags = 0x08000000 if os.name == "nt" else 0
    with log.open("a", encoding="utf-8") as fh:
        r = subprocess.run(
            [str(py), "main.py", "--listen", "127.0.0.1", "--port", "8188", "--disable-auto-launch"],
            cwd=str(comfy),
            env=env,
            stdout=fh,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
        code = int(r.returncode or 0)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        fh.write(f"==== {stamp} ComfyUI termino (codigo {code}) ====\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
