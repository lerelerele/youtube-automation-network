"""Ritmo de subidas a YouTube (04-12-2026, aprobado por el dueño).

videos.insert tiene su propio cupo: 100 subidas por proyecto y día de cuota PT (se reinicia a las 09:00 de Madrid en
invierno). Sin ritmo, la fábrica las gastaba todas antes de medianoche y el resto del día fallaba con 429.

settings.toml [publish.pacing]:
    enabled = true
    min_interval_minutes = 15         # intervalo base; si falla por uploadLimitExceeded o 429, sube interval_step_minutes (hasta interval_max_minutes)
    interval_step_minutes = 1
    interval_max_minutes = 120
    interval_ease_after_successes = 0 # 0 = no baja solo; si >0, baja 1 min tras N subidas correctas (sigue acotado al base)
    max_uploads_per_day = 0           # 0 = sin techo diario (el límite de YouTube es de ráfaga, no un cupo diario nuestro)
    channel_limit_probe_hours = 0.5   # tras uploadLimitExceeded se prueba 1 subida cada 30 min
    not_before = "2026-12-04 09:00"   # hora de Madrid: nada se sube antes (opcional)

Si no toca subir (techo, intervalo, not_before o un 429 anterior), la subida NO se intenta: la publicación queda
'pending' (en cola) y se sube más tarde desde la cola, con la idempotencia de siempre (marcador yan-<sha16> y bloqueo).
Prioridad de la cola: vídeos largos (-L) primero, luego el más antiguo. Un registro pending antiguo sin fecha
(id 41, huérfano del 20-11) nunca entra en la cola.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime

from .. import db

log = logging.getLogger("yan.publish.pacing")
DEFAULTS = {"enabled": False, "max_uploads_per_day": 0, "min_interval_minutes": 15, "not_before": "",
            "channel_limit_probe_hours": 0.5, "interval_step_minutes": 1, "interval_max_minutes": 120,
            "interval_ease_after_successes": 0}
PT_OFFSET = 8 * 3600
SLOT_STALE_S = 30 * 60
# En cola: pending con fecha, o uploading abandonado (bloqueo caducado). El huérfano sin fecha queda fuera.
QUEUE_WHERE = ("created_at IS NOT NULL AND (status='pending' OR (status='uploading' AND COALESCE(locked_at,0) < ?))")
ORDER = "ORDER BY CASE WHEN video_id LIKE '%-L' THEN 0 ELSE 1 END, created_at, id"

SCHEMA = """
CREATE TABLE IF NOT EXISTS upload_pacing (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  slot_owner TEXT, slot_at REAL, blocked_until REAL, blocked_reason TEXT,
  channel_blocked INTEGER DEFAULT 0, probe_at REAL, breaker_logged INTEGER DEFAULT 0
);
"""
GATE_COLUMNS = {"channel_blocked": "INTEGER DEFAULT 0", "probe_at": "REAL", "breaker_logged": "INTEGER DEFAULT 0",
                "interval_minutes": "INTEGER", "successes_since_step": "INTEGER DEFAULT 0"}


def cfg(settings: dict | None) -> dict:
    raw = settings or {}
    if "min_interval_minutes" in raw or "max_uploads_per_day" in raw:
        return {**DEFAULTS, **raw}          # already a pacing table
    return {**DEFAULTS, **((raw.get("publish") or {}).get("pacing") or {})}


def pt_bounds(now: float) -> tuple[float, float]:
    start = ((now - PT_OFFSET) // 86400) * 86400 + PT_OFFSET
    return start, start + 86400


def parse_local(s: str) -> float | None:
    s = (s or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).timestamp()      # hora local = Madrid (reloj del PC)
        except ValueError:
            pass
    return None


def _gate(con) -> dict:
    con.executescript(SCHEMA)
    have = {r[1] for r in con.execute("PRAGMA table_info(upload_pacing)")}
    for name, typ in GATE_COLUMNS.items():
        if name not in have:
            con.execute(f"ALTER TABLE upload_pacing ADD COLUMN {name} {typ}")
    con.execute("INSERT OR IGNORE INTO upload_pacing(id) VALUES(1)")
    return dict(con.execute("SELECT * FROM upload_pacing WHERE id=1").fetchone())


def current_interval_minutes(settings: dict | None = None, g: dict | None = None) -> int:
    """Intervalo vigente (minutos): el de la tabla, o el base de settings si aún no se ha subido."""
    c = cfg(settings)
    base = int(c.get("min_interval_minutes") or 15)
    mx = int(c.get("interval_max_minutes") or 120)
    if g is None:
        with db.connect() as con:
            g = _gate(con)
    stored = g.get("interval_minutes")
    if stored is None:
        return max(0, base)
    return max(base, min(mx, int(stored)))


def bump_interval(settings: dict | None = None) -> int:
    """Tras un 429 o uploadLimitExceeded: sube el intervalo un paso, hasta el máximo. No toca el corte."""
    c = cfg(settings)
    base = int(c.get("min_interval_minutes") or 15)
    step = max(0, int(c.get("interval_step_minutes") or 1))
    mx = int(c.get("interval_max_minutes") or 120)
    with db.connect() as con:
        g = _gate(con)
        cur = current_interval_minutes(settings, g)
        new = min(mx, max(base, cur + step))
        con.execute("UPDATE upload_pacing SET interval_minutes=?, successes_since_step=0 WHERE id=1", (new,))
    if new != cur:
        log.info("intervalo de subidas: %s -> %s min (tras fallo de cuota o límite del canal)", cur, new)
    return new


def note_success(settings: dict | None = None) -> int:
    """Tras una subida correcta. Solo baja el intervalo si interval_ease_after_successes > 0 (apagado por defecto)."""
    c = cfg(settings)
    n = int(c.get("interval_ease_after_successes") or 0)
    with db.connect() as con:
        g = _gate(con)
        cur = current_interval_minutes(settings, g)
        if n <= 0:
            return cur
        succ = int(g.get("successes_since_step") or 0) + 1
        base = int(c.get("min_interval_minutes") or 15)
        if succ >= n and cur > base:
            new = max(base, cur - 1)
            con.execute("UPDATE upload_pacing SET interval_minutes=?, successes_since_step=0 WHERE id=1", (new,))
            log.info("intervalo de subidas: %s -> %s min (tras %s subidas correctas)", cur, new, n)
            return new
        con.execute("UPDATE upload_pacing SET successes_since_step=? WHERE id=1", (succ,))
        return cur


def is_channel_limit_error(e: Exception) -> bool:
    """Límite del CANAL en YouTube (HTTP 400 uploadLimitExceeded), no el cupo de la API. Ventana móvil ~24 h."""
    s = str(e)
    return "uploadLimitExceeded" in s or "exceeded the number of videos" in s


def is_quota_error(e: Exception) -> bool:
    s = str(e)
    status = getattr(getattr(e, "resp", None), "status", None)
    return (status == 429 or "429" in s) and ("Quota exceeded" in s or "quotaExceeded" in s or "rateLimitExceeded" in s
                                              or "Video Uploads" in s)


def uploaded_today(con, now: float) -> int:
    a, b = pt_bounds(now)
    return con.execute("SELECT COUNT(*) FROM publications WHERE status='uploaded' AND uploaded_at>=? AND uploaded_at<?",
                       (a, b)).fetchone()[0]


def last_upload(con) -> float | None:
    return con.execute("SELECT MAX(uploaded_at) FROM publications WHERE status='uploaded'").fetchone()[0]


def _blocks_path():
    from ..config import data_dir
    return data_dir() / "upload_channel_blocks.json"


def channel_blocks(now: float | None = None) -> dict:
    """07-12-2026: each topic has its own YouTube channel, each with its own upload limit. {slug: probe_at}
    of the channels whose limit is active (a channel at its limit no longer stops the others)."""
    import json
    now = now or time.time()
    try:
        d = json.loads(_blocks_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in d.items() if v and now < float(v)}


def _save_blocks(d: dict) -> None:
    import json
    p = _blocks_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def queue(con, now: float | None = None) -> list[dict]:
    now = now or time.time()
    blocked = channel_blocks(now)
    return [dict(r) for r in con.execute(
        f"SELECT id, video_id, channel, status, created_at FROM publications WHERE {QUEUE_WHERE} {ORDER}",
        (now - 3 * 3600,)) if r["channel"] not in blocked]


def _decide(con, c: dict, pub_id: int, now: float) -> tuple[bool, str]:
    g = _gate(con)
    nb = parse_local(str(c.get("not_before") or ""))
    if nb and now < nb:
        return False, f"antes de {c['not_before']}"
    if g.get("blocked_until") and now < g["blocked_until"]:
        return False, "cupo de subidas agotado (429); se reanuda al reinicio del cupo"
    if g.get("channel_blocked") and now < (g.get("probe_at") or 0):
        when = datetime.fromtimestamp(g["probe_at"]).strftime("%H:%M")
        return False, f"límite de subidas del canal (YouTube); próxima prueba a las {when}"
    cap = int(c.get("max_uploads_per_day") or 0)
    if cap > 0:
        n = uploaded_today(con, now)
        if n >= cap:
            return False, f"techo diario {n}/{cap}"
    last = last_upload(con)
    gap_min = current_interval_minutes(c, g)
    gap = float(gap_min) * 60
    if last and now - last < gap:
        return False, f"intervalo mínimo ({gap_min} min): faltan {int((gap - (now - last)) / 60) + 1} min"
    q = queue(con, now)
    if q and q[0]["id"] != pub_id:
        return False, f"hay {len(q)} en cola; el primero es {q[0]['video_id']}"
    return True, "ok"


def check(settings: dict, pub_id: int, now: float | None = None) -> tuple[bool, str]:
    """Solo lectura: ¿puede subirse ahora esta publicación? (sin reservar hueco)."""
    c = cfg(settings)
    if not c["enabled"]:
        return True, "ritmo desactivado"
    with db.connect() as con:
        return _decide(con, c, pub_id, now or time.time())


def admit(settings: dict, pub_id: int, now: float | None = None) -> tuple[bool, str, str | None]:
    """Como check(), pero si deja pasar reserva el hueco global (un solo proceso sube a la vez)."""
    c = cfg(settings)
    if not c["enabled"]:
        return True, "ritmo desactivado", None
    now = now or time.time()
    owner = f"{os.getpid()}-{threading.get_ident()}-{now:.3f}"
    with db.connect() as con:
        con.execute("BEGIN IMMEDIATE")
        g = _gate(con)
        if g.get("slot_owner") and now - (g.get("slot_at") or 0) < SLOT_STALE_S:
            return False, "otra subida en curso", None
        ok, why = _decide(con, c, pub_id, now)
        if ok:
            con.execute("UPDATE upload_pacing SET slot_owner=?, slot_at=? WHERE id=1", (owner, now))
    return (True, "ok", owner) if ok else (False, why, None)

def release(owner: str | None) -> None:
    if not owner:
        return
    with db.connect() as con:
        _gate(con)
        con.execute("UPDATE upload_pacing SET slot_owner=NULL, slot_at=NULL WHERE id=1 AND slot_owner=?", (owner,))


def block_until_reset(reason: str, now: float | None = None) -> None:
    now = now or time.time()
    _, end = pt_bounds(now)
    with db.connect() as con:
        _gate(con)
        con.execute("UPDATE upload_pacing SET blocked_until=?, blocked_reason=? WHERE id=1", (end, reason[:200]))


def trip_channel_breaker(reason: str, settings: dict | None = None, now: float | None = None,
                         channel: str | None = None) -> bool:
    """Abre el corte por límite del canal: bloquea TODAS las subidas hasta la próxima prueba (cada
    channel_limit_probe_hours). Devuelve True solo la primera vez (para registrarlo una sola vez)."""
    now = now or time.time()
    raw = cfg(settings).get("channel_limit_probe_hours")
    hours = 0.5 if raw is None else float(raw)
    if channel:                     # 07-12-2026: only THIS channel waits; the others keep uploading
        d = channel_blocks(now)
        first = channel not in d
        d[channel] = now + hours * 3600
        _save_blocks(d)
        if first:
            log.warning("límite de subidas del canal de YouTube de %s (uploadLimitExceeded): ese canal espera; "
                        "próxima prueba a las %s", channel, datetime.fromtimestamp(d[channel]).strftime("%H:%M"))
        return first
    with db.connect() as con:
        g = _gate(con)
        first = not g.get("channel_blocked")
        con.execute("UPDATE upload_pacing SET channel_blocked=1, probe_at=?, breaker_logged=1 WHERE id=1",
                    (now + hours * 3600,))
    if first:
        when = datetime.fromtimestamp(now + hours * 3600).strftime("%H:%M")
        log.warning("límite de subidas del canal de YouTube (uploadLimitExceeded): se bloquean todas las subidas; "
                    "próxima prueba a las %s", when)
    return first


def clear_channel_breaker(channel: str | None = None) -> None:
    """Una subida salió bien: se cierra el corte y se vuelve al ritmo normal."""
    if channel:
        d = channel_blocks()
        if d.pop(channel, None):
            _save_blocks(d)
            log.info("%s: una subida salió bien, se reanuda ese canal", channel)
    with db.connect() as con:
        g = _gate(con)
        if g.get("channel_blocked"):
            con.execute("UPDATE upload_pacing SET channel_blocked=0, probe_at=NULL, breaker_logged=0 WHERE id=1")
            log.info("una subida salió bien: se reanuda el ritmo normal")


def drain(settings: dict, limit: int = 1) -> list[dict]:
    """Una pasada = como mucho UN intento de subida (el primero de la cola: largos primero, luego el más antiguo).
    limit se ignora si es > 1: ninguna pasada sube más de un vídeo. No vuelve a renderizar."""
    from ..config import load_channel
    from ..pipeline import publish
    from .youtube import has_token
    with db.connect() as con:
        q = queue(con)
    # 07-12-2026: a topic whose own YouTube channel has no login yet waits in the queue (never opens a browser)
    ok_ch = {}
    q = [r for r in q if ok_ch.setdefault(r["channel"], has_token(load_channel(r["channel"])))]
    if not q:
        return []
    head = q[0]
    ok, why = check(settings, head["id"])
    if not ok:
        return [{"status": "waiting", "reason": why, "video_id": head["video_id"]}]
    try:
        res = publish(load_channel(head["channel"]), head["video_id"], dry_run=False, privacy="private")
    except Exception as e:
        # se queda en cola; upload() ya lo dejó pending si fue 429 o límite del canal
        return [{"video_id": head["video_id"], "status": "error", "error": f"{type(e).__name__}: {str(e)[:200]}"}]
    return [{"video_id": head["video_id"], "status": res.get("status"), "youtube_id": res.get("youtube_id")}]
