"""Vigilante de la fábrica (02-12-2026, dueño: «Aviso automático y reinicio controlado»).

    .venv\\Scripts\\pythonw.exe -m yan.watchdog            # lo lanza la tarea programada YAN-vigilante cada 10 min
    .venv\\Scripts\\python.exe  -m yan.watchdog --dry-run  # dice qué haría, sin tocar nada ni avisar
    .venv\\Scripts\\python.exe  -m yan.watchdog --status   # estado guardado y últimos avisos

Cada pasada es corta (no se queda esperando horas): lleva un pequeño estado en data/watchdog.json.

Avisa (notificación de Windows + data/alerts/alertas.log + data/ALERTA.txt; nada sale del PC) si:
  * no termina ningún vídeo en 2 h (4 h si hay un vídeo largo en marcha),
  * el trabajador o el lanzador de la fábrica no están vivos,
  * el registro muestra un bucle de errores (3+ «error inesperado» en 60 min),
  * algo del propio reinicio falla.
Reinicio controlado (el mismo mecanismo que `python -m yan stop`):
  * código yan/*.py más nuevo que el arranque del trabajador (y sin cambios en los últimos 15 min, y compila):
    escribe data/STOP, espera a que acabe el vídeo en curso y lanza la tarea YAN-fabrica;
  * fábrica muerta (sin «parada solicitada» en el registro): lanza la tarea;
  * fábrica colgada (el registro sin actividad 90 min): mata el árbol de procesos y lanza la tarea.
  Mientras espera la parada nunca mata por tiempo si el registro sigue moviéndose.
ComfyUI (independiente de la fábrica; no la reinicia):
  * cada pasada consulta http://127.0.0.1:8188/system_stats (con reintentos cortos);
  * si no responde, y no está en el margen de arranque (~3 min tras un relanzamiento), relanza la tarea
    YAN-comfyui; como mucho 3 relanzamientos por hora (si se supera, avisa en el registro y no relanza más).
Límites de la fábrica: como mucho 1 reinicio por hora; tras 3 reinicios fallidos seguidos deja de reiniciar y avisa
(se rearma borrando data/watchdog.json). Una parada a mano (`python -m yan stop`, Ctrl+C) se respeta: avisa
una vez y no la arranca. data/WATCHDOG_PAUSE = vigilante en pausa.

settings.toml [watchdog] (todo opcional): ver DEFAULTS.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from .config import ROOT, data_dir, settings

DEFAULTS = {
    "enabled": True,
    "task_name": "YAN-fabrica",
    "no_video_alert_minutes": 120,
    "long_video_alert_minutes": 240,
    "hung_minutes": 90,
    "crash_loop_errors": 3,
    "crash_loop_window_minutes": 60,
    "code_settle_minutes": 15,
    "min_minutes_between_restarts": 60,
    "max_failed_restarts": 3,
    "stop_warn_minutes": 300,
    "start_check_minutes": 10,
    "start_grace_minutes": 4,
    "alert_repeat_minutes": 120,
    "toast": True,
    "comfyui_enabled": True,
    "comfyui_url": "http://127.0.0.1:8188/system_stats",
    "comfyui_task": "YAN-comfyui",
    "comfyui_retries": 2,
    "comfyui_retry_seconds": 2,
    "comfyui_startup_grace_minutes": 3,
    "comfyui_max_relaunches_per_hour": 3,
    "comfyui_probe_timeout": 5,
}
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
TS = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ ")


def cfg(st: dict | None = None) -> dict:
    st = st if st is not None else settings()
    return {**DEFAULTS, **(st.get("watchdog") or {})}


def state_path() -> Path:
    return data_dir() / "watchdog.json"


def load_state() -> dict:
    try:
        return json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(s: dict) -> None:
    state_path().parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, state_path())


# ------------------------------------------------------------------ facts
def processes() -> list[dict]:
    """Factory processes (optional powershell wrapper, python/pythonw launcher, worker), from Win32_Process."""
    if sys.platform != "win32":
        return []
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe' OR Name='powershell.exe'\" | "
          "Where-Object { $_.CommandLine -match 'yan factory|producir\\.ps1' -and $_.CommandLine -notmatch 'Get-CimInstance' } | "
          "ForEach-Object { [pscustomobject]@{pid=$_.ProcessId; ppid=$_.ParentProcessId; name=$_.Name; cmd=$_.CommandLine; "
          "created=[int64](($_.CreationDate.ToUniversalTime() - [datetime]'1970-01-01').TotalSeconds)} } | ConvertTo-Json -Compress")
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                         text=True, timeout=60, creationflags=NO_WINDOW).stdout.strip()
    if not out:
        return []
    d = json.loads(out)
    return d if isinstance(d, list) else [d]


def farm(procs: list[dict]) -> dict:
    """{'wrapper', 'launcher', 'worker'} -> process dict or None."""
    py = [p for p in procs if "python" in (p.get("name") or "").lower() and re.search(r"-m\s+yan\s+factory", p.get("cmd") or "")]
    wrapper = next((p for p in procs if "powershell" in (p.get("name") or "").lower()
                    and "producir.ps1" in (p.get("cmd") or "")), None)
    pids = {p["pid"] for p in py}
    worker = next((p for p in py if p.get("ppid") in pids), None)          # the venv launcher starts the real python
    launcher = next((p for p in py if worker and p["pid"] == worker.get("ppid")), None)
    if worker is None and py:                                             # no launcher in between
        worker = launcher = py[0]
    return {"wrapper": wrapper, "launcher": launcher, "worker": worker}


def latest_log(logs: Path | None = None) -> Path | None:
    logs = logs or data_dir() / "logs"
    files = sorted(logs.glob("factory-*.log"), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def _ts(line: str) -> float | None:
    m = TS.match(line)
    return time.mktime(datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").timetuple()) if m else None


def log_facts(path: Path | None, now: float, window_s: float = 3600, tail_bytes: int = 3_000_000) -> dict:
    f = {"log": str(path) if path else None, "activity": None, "last_ready": None, "errors_recent": 0,
         "deliberate_stop": False, "idle": False, "long_in_progress": False, "last_start": None}
    if not path or not path.exists():
        return f
    f["activity"] = path.stat().st_mtime
    with open(path, "rb") as fh:
        size = fh.seek(0, 2)
        fh.seek(max(0, size - tail_bytes))
        lines = fh.read().decode("utf-8", "replace").splitlines()
    last_long = last_end = None
    last_sig = ""
    for ln in lines:
        t = _ts(ln)
        if t is None:
            continue
        if "LISTO" in ln:
            f["last_ready"] = t
        if "error inesperado" in ln and now - t <= window_s:
            f["errors_recent"] += 1
        if "Entra en vídeo largo" in ln:
            last_long = t
        if "fábrica en marcha" in ln:
            f["last_start"] = t
            last_end = None
        if "parada solicitada" in ln or "interrumpida con Ctrl+C" in ln:
            last_end = t
        if " INFO " in ln or " WARNING " in ln or " ERROR " in ln:
            last_sig = ln
    f["deliberate_stop"] = last_end is not None
    f["idle"] = "sin temas nuevos" in last_sig
    f["long_in_progress"] = bool(last_long and (f["last_ready"] is None or last_long > f["last_ready"]))
    return f


def code_mtime(root: Path | None = None) -> float:
    root = root or ROOT / "yan"
    return max((p.stat().st_mtime for p in root.rglob("*.py") if "__pycache__" not in p.parts), default=0.0)


def code_compiles(python: str | None = None) -> tuple[bool, str]:
    python = python or str(ROOT / ".venv" / "Scripts" / "python.exe")
    if not Path(python).exists():
        python = sys.executable
    try:
        r = subprocess.run([python, "-c", "import compileall,sys; ok=compileall.compile_dir('yan', quiet=1); "
                            "import yan.factory, yan.pipeline, yan.teaser, yan.content.script; sys.exit(0 if ok else 1)"],
                           cwd=str(ROOT), capture_output=True, text=True, timeout=300, creationflags=NO_WINDOW)
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
    return r.returncode == 0, (r.stderr or r.stdout)[-600:]


def gather(now: float | None = None) -> dict:
    now = now or time.time()
    c = cfg()
    procs = processes()
    fm = farm(procs)
    lf = log_facts(latest_log(), now, c["crash_loop_window_minutes"] * 60)
    return {"now": now, "farm": fm, "log": lf, "code_mtime": code_mtime(),
            "stop_file": (data_dir() / "STOP").exists(), "paused": (data_dir() / "WATCHDOG_PAUSE").exists()}



# ------------------------------------------------------------------ ComfyUI (independent of the farm)
def probe_comfyui(url: str, timeout: float = 5) -> tuple[bool, str]:
    """One GET to /system_stats. Returns (ok, reason). No side effects."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            if 200 <= getattr(r, "status", 200) < 300:
                return True, "ok"
            return False, f"HTTP {r.status}"
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:180]}"


def comfyui_up(c: dict, probe=None, sleep=time.sleep) -> tuple[bool, str]:
    """Short retries so a single hiccup does not count as a crash."""
    url = c.get("comfyui_url") or DEFAULTS["comfyui_url"]
    timeout = float(c.get("comfyui_probe_timeout") or 5)
    probe = probe or (lambda u: probe_comfyui(u, timeout))
    retries = int(c.get("comfyui_retries") or 0)
    delay = float(c.get("comfyui_retry_seconds") or 0)
    last = "sin respuesta"
    for i in range(max(0, retries) + 1):
        ok, last = probe(url)
        if ok:
            return True, "ok"
        if i < retries:
            sleep(delay)
    return False, last


def decide_comfy(up: bool, why: str, state: dict, c: dict, now: float) -> dict:
    """Pure: whether to relaunch YAN-comfyui. Never changes the farm phase or action."""
    st = json.loads(json.dumps(state or {}))
    comfy = dict(st.get("comfy") or {})
    comfy["last_check"] = now
    relaunches = [t for t in (comfy.get("relaunches") or []) if now - t < 3600]
    alerts: list[tuple[str, str, str]] = []
    action = "none"
    task = c.get("comfyui_task") or DEFAULTS["comfyui_task"]
    if up:
        comfy.update(ok=True, last_ok=now, reason="ok")
        message = "ComfyUI: ok"
    else:
        comfy["ok"] = False
        grace = float(c.get("comfyui_startup_grace_minutes") or 3) * 60
        last = float(comfy.get("last_relaunch") or 0)
        cap = int(c.get("comfyui_max_relaunches_per_hour") or 3)
        if last and now - last < grace:
            left = int((grace - (now - last)) / 60) + 1
            comfy["reason"] = why
            message = f"ComfyUI no responde ({why}); margen de arranque ({left} min)"
        elif len(relaunches) >= cap:
            comfy["reason"] = why
            message = (f"ComfyUI no responde ({why}); no relanzo "
                       f"(ya {len(relaunches)} relanzamientos en la última hora)")
            alerts.append(("comfy_rate_limited", "YAN: ComfyUI no responde", message))
        else:
            action = "start"
            relaunches.append(now)
            comfy.update(reason=why, last_relaunch=now, relaunches=relaunches)
            message = f"ComfyUI no responde ({why}); relanzo {task}"
    if "relaunches" not in comfy:
        comfy["relaunches"] = relaunches
    st["comfy"] = comfy
    return {"action": action, "why": message, "state": st, "alerts": alerts}


def relaunch_comfyui(task: str, log, dry: bool) -> bool:
    """Start-ScheduledTask YAN-comfyui. If the task is still Running but the port is dead, stop it first.
    Never touches the farm."""
    if dry:
        log(f"[dry-run] lanzaría Start-ScheduledTask {task}")
        return True
    ps = (f"$t = Get-ScheduledTask -TaskName '{task}' -ErrorAction Stop; "
          f"if ($t.State -eq 'Running') {{ Stop-ScheduledTask -TaskName '{task}'; Start-Sleep -Seconds 3 }}; "
          f"Start-ScheduledTask -TaskName '{task}'")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=120, creationflags=NO_WINDOW)
    except Exception as e:
        log(f"Start-ScheduledTask {task}: {type(e).__name__}: {e}")
        return False
    err = (r.stderr or "").strip()[:200]
    log(f"Start-ScheduledTask {task}: código {r.returncode}" + (f" {err}" if err else ""))
    return r.returncode == 0


# ------------------------------------------------------------------ decision (pure: tested without Windows)
def _mins(sec: float) -> int:
    return int(round(sec / 60))


def decide(facts: dict, state: dict, c: dict) -> dict:
    """-> {"action": none|stop|start|kill_start, "alerts": [(key, title, text)], "state": new state, "why": str}"""
    now = facts["now"]
    st = json.loads(json.dumps(state or {}))
    st.setdefault("phase", "idle")
    st.setdefault("restarts", [])
    st.setdefault("failed", 0)
    alerts: list[tuple[str, str, str]] = []
    out = {"action": "none", "alerts": alerts, "state": st, "why": ""}
    if facts.get("paused"):
        out["why"] = "vigilante en pausa (data/WATCHDOG_PAUSE)"
        return out
    w = facts["farm"].get("worker")
    lf = facts["log"]
    act_age = now - lf["activity"] if lf.get("activity") else None
    hung = w is not None and act_age is not None and act_age > c["hung_minutes"] * 60

    if st["phase"] == "stopping":
        if w is None:
            out.update(action="start", why="la fábrica terminó el vídeo y se paró: la arranco")
            st.update(phase="starting", since=now)
        elif hung:
            out.update(action="kill_start", why=f"no termina y el registro lleva {_mins(act_age)} min quieto: colgada")
            st.update(phase="starting", since=now)
        else:
            waited = now - st.get("since", now)
            if waited > c["stop_warn_minutes"] * 60:
                alerts.append(("stop_slow", "YAN: la parada tarda",
                               f"Pedí la parada hace {_mins(waited)} min y sigue trabajando (registro activo). Sigo esperando."))
            out["why"] = f"esperando a que acabe el vídeo en curso ({_mins(waited)} min)"
        return out

    if st["phase"] == "starting":
        since = st.get("since", now)
        started = w is not None and (w.get("created") or 0) >= since - 120
        if started and now - since >= c["start_check_minutes"] * 60:
            if lf["errors_recent"] >= c["crash_loop_errors"] and (lf.get("last_start") or 0) >= since - 120:
                st["failed"] += 1
                st["phase"] = "idle"
                alerts.append(("restart_failed", "YAN: el reinicio no ha ido bien",
                               f"Arrancó pero el registro muestra {lf['errors_recent']} errores seguidos."))
            else:
                st.update(phase="idle", failed=0, last_ok=now)
                out["why"] = f"reinicio correcto (trabajador {w.get('pid')})"
                st["log_note"] = out["why"]
        elif not started and now - since >= c["start_grace_minutes"] * 60:
            st["failed"] += 1
            st["phase"] = "idle"
            alerts.append(("restart_failed", "YAN: la fábrica no arranca",
                           f"Lancé la tarea {c['task_name']} y no aparece el trabajador (intento fallido {st['failed']})."))
        else:
            out["why"] = "comprobando el arranque"
            return out
        if st["failed"] >= c["max_failed_restarts"] and not st.get("gave_up"):
            st["gave_up"] = True
            alerts.append(("gave_up", "YAN: dejo de reiniciar la fábrica",
                           f"{st['failed']} reinicios fallidos seguidos. Revísala; para rearmar el vigilante borra data/watchdog.json."))
        return out

    # ---- idle: watch
    reasons, action = [], "none"
    if w is None:
        if lf.get("deliberate_stop") or facts.get("stop_file"):
            alerts.append(("manual_stop", "YAN: fábrica parada a mano",
                           "La fábrica se paró con «python -m yan stop» o Ctrl+C. No la arranco; cuando quieras: "
                           f"Start-ScheduledTask {c['task_name']}."))
            out["why"] = "parada a mano: no la toco"
            return out
        reasons.append("la fábrica no está en marcha (ni trabajador ni lanzador)")
        action = "start"
        alerts.append(("dead", "YAN: la fábrica no está en marcha", "El trabajador de la fábrica no existe y no hubo parada pedida."))
    else:
        if facts["farm"].get("launcher") is None:
            alerts.append(("no_launcher", "YAN: falta el lanzador", f"El trabajador {w.get('pid')} sigue, pero su lanzador no."))
        if hung:
            reasons.append(f"colgada: el registro lleva {_mins(act_age)} min sin moverse")
            action = "kill_start"
            alerts.append(("hung", "YAN: fábrica colgada", reasons[-1]))
        newest = facts.get("code_mtime") or 0
        if action == "none" and newest > (w.get("created") or 0) + 5:
            if now - newest >= c["code_settle_minutes"] * 60:
                reasons.append("hay código nuevo en yan/ que la fábrica no ha cargado")
                action = "stop"
            else:
                out["why"] = "código nuevo, espero a que dejen de editarlo"
        if lf["errors_recent"] >= c["crash_loop_errors"]:
            alerts.append(("crash_loop", "YAN: bucle de errores",
                           f"{lf['errors_recent']} «error inesperado» en la última hora ({Path(lf['log'] or '').name})."))
        last = lf.get("last_ready") or lf.get("last_start") or (w.get("created") or now)
        limit = c["long_video_alert_minutes"] if lf.get("long_in_progress") else c["no_video_alert_minutes"]
        if now - last > limit * 60:
            extra = " Está esperando temas nuevos." if lf.get("idle") else (" Hay un vídeo largo en marcha." if lf.get("long_in_progress") else "")
            alerts.append(("no_video", "YAN: sin vídeos nuevos",
                           f"Ningún vídeo terminado en {_mins(now - last)} min.{extra}"))

    if action != "none":
        recent = [t for t in st["restarts"] if now - t < c["min_minutes_between_restarts"] * 60]
        if st.get("gave_up"):
            alerts.append(("gave_up", "YAN: reinicio automático desactivado",
                           "Hubo 3 reinicios fallidos; no reinicio más. Para rearmar: borra data/watchdog.json. Motivo: " + "; ".join(reasons)))
            action = "none"
        elif recent:
            alerts.append(("rate_limited", "YAN: reinicio pendiente",
                           f"Haría falta reiniciar ({'; '.join(reasons)}), pero ya hubo uno hace {_mins(now - recent[-1])} min."))
            action = "none"
    if action != "none":
        st["restarts"] = [t for t in st["restarts"] if now - t < 86400] + [now]
        st["reason"] = "; ".join(reasons)
        st["since"] = now
        st["phase"] = "stopping" if action == "stop" else "starting"
    out.update(action=action, why=out["why"] or "; ".join(reasons) or "todo en orden")
    return out


# ------------------------------------------------------------------ effects
def _alert_files(text: str) -> None:
    d = data_dir() / "alerts"
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "alertas.log", "a", encoding="utf-8") as fh:
        fh.write(text + "\n")


def toast(title: str, text: str) -> None:
    """Windows notification, local only. Text goes through env vars (no quoting tricks)."""
    if sys.platform != "win32":
        return
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
          "$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
          "$n = $x.GetElementsByTagName('text'); $n.Item(0).AppendChild($x.CreateTextNode($env:YAN_T)) | Out-Null;"
          "$n.Item(1).AppendChild($x.CreateTextNode($env:YAN_M)) | Out-Null;"
          "$id = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($id).Show([Windows.UI.Notifications.ToastNotification]::new($x))")
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], timeout=60,
                       env={**os.environ, "YAN_T": title[:120], "YAN_M": text[:480]},
                       capture_output=True, creationflags=NO_WINDOW)
    except Exception:
        pass


def emit(alerts: list, state: dict, c: dict, now: float, dry: bool, log) -> None:
    sent = state.setdefault("alerts", {})
    open_lines = []
    for key, title, text in alerts:
        line = f"{datetime.fromtimestamp(now):%Y-%m-%d %H:%M} {title}: {text}"
        open_lines.append(line)
        if now - float(sent.get(key, 0)) < c["alert_repeat_minutes"] * 60:
            continue
        log(("[dry-run] avisaría: " if dry else "AVISO: ") + line)
        if dry:
            continue
        sent[key] = now
        _alert_files(line)
        if c.get("toast", True):
            toast(title, text)
    if dry:
        return
    cur = data_dir() / "ALERTA.txt"
    if open_lines:
        cur.write_text("Avisos abiertos del vigilante de YAN (se borra solo cuando todo va bien):\n" + "\n".join(open_lines) + "\n",
                       encoding="utf-8")
    elif cur.exists():
        cur.unlink()


def do(action: str, facts: dict, c: dict, log, dry: bool) -> bool:
    fm = facts["farm"]
    if action == "none":
        return True
    if action == "stop":
        ok, why = code_compiles()
        if not ok:
            log("el código nuevo no compila/importa; no reinicio: " + why.replace("\n", " ")[:300])
            return False
        if dry:
            log("[dry-run] escribiría data/STOP (python -m yan stop) y esperaría a que acabe el vídeo en curso")
            return True
        from .factory import request_stop
        request_stop()
        log("parada pedida (data/STOP): la fábrica termina el vídeo en curso y se para")
        return True
    if action == "kill_start":
        top = fm.get("wrapper") or fm.get("launcher") or fm.get("worker")
        if top:
            if dry:
                log(f"[dry-run] mataría el árbol de procesos {top['pid']} (colgada)")
            else:
                subprocess.run(["taskkill", "/PID", str(top["pid"]), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
                log(f"árbol de procesos {top['pid']} terminado (colgada)")
                time.sleep(5)
    if action in ("start", "kill_start"):
        if dry:
            log(f"[dry-run] lanzaría Start-ScheduledTask {c['task_name']}")
            return True
        stop = data_dir() / "STOP"
        if stop.exists():
            stop.unlink()        # the factory also removes it on start; a stale one must not stop the new run
        wr = fm.get("wrapper")
        if action == "start" and wr and not fm.get("worker"):
            subprocess.run(["taskkill", "/PID", str(wr["pid"]), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
            time.sleep(3)
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            f"Start-ScheduledTask -TaskName '{c['task_name']}'"], capture_output=True, text=True,
                           timeout=120, creationflags=NO_WINDOW)
        log(f"Start-ScheduledTask {c['task_name']}: código {r.returncode} {r.stderr.strip()[:200]}")
        return r.returncode == 0
    return True


def run_once(dry: bool = False, now: float | None = None) -> dict:
    c = cfg()
    logs = data_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []

    def log(msg: str):
        lines.append(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}")

    if not c.get("enabled", True):
        return {"action": "none", "why": "vigilante desactivado en settings.toml"}
    facts = gather(now)
    state = load_state()
    res = decide(facts, state, c)
    w = facts["farm"].get("worker")
    log(f"{'[dry-run] ' if dry else ''}fase={state.get('phase', 'idle')}->{res['state']['phase']} acción={res['action']} "
        f"trabajador={w.get('pid') if w else '-'} motivo: {res['why']}")
    ok = do(res["action"], facts, c, log, dry)
    if not ok and res["action"] != "none":
        res["state"]["phase"] = "idle"
        res["alerts"].append(("action_failed", "YAN: no pude reiniciar", lines[-1][20:]))
    if c.get("comfyui_enabled", True):
        up, why = comfyui_up(c)
        cres = decide_comfy(up, why, res["state"], c, facts["now"])
        res["state"] = cres["state"]
        res["alerts"].extend(cres["alerts"])
        log(("[dry-run] " if dry else "") + cres["why"])
        if cres["action"] == "start":
            relaunch_comfyui(c.get("comfyui_task") or DEFAULTS["comfyui_task"], log, dry)
    emit(res["alerts"], res["state"], c, facts["now"], dry, log)
    if not dry:
        save_state(res["state"])
        with open(logs / f"watchdog-{datetime.now():%Y%m}.log", "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    res["log"] = lines
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m yan.watchdog")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args(argv)
    if a.status:
        print(json.dumps(load_state(), ensure_ascii=False, indent=1))
        return 0
    res = run_once(dry=a.dry_run)
    if sys.stdout:
        try:
            print("\n".join(res.get("log", [])))
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
