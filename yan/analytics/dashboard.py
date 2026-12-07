"""Static HTML control panel built from SQLite + run folders: python -m yan dashboard
Writes data/dashboard.html (no server, no JS dependencies)."""
from __future__ import annotations

import html
import json
import time
from pathlib import Path

from .. import db
from ..config import data_dir, list_channels, load_channel

CSS = """body{font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;margin:24px;color:#111;background:#fafafa}
h1{font-size:22px}h2{font-size:17px;margin-top:28px;border-bottom:1px solid #ddd;padding-bottom:4px}
table{border-collapse:collapse;width:100%;background:#fff;margin:8px 0}td,th{border:1px solid #e3e3e3;padding:5px 8px;
text-align:left;vertical-align:top}th{background:#f1f1f1}.ok{color:#137333}.bad{color:#b3261e}.muted{color:#666}
code{background:#f1f1f1;padding:1px 4px;border-radius:3px}"""


def _e(x):
    return html.escape("" if x is None else str(x))


def _table(head, rows):
    return ("<table><tr>" + "".join(f"<th>{_e(h)}</th>" for h in head) + "</tr>" +
            "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>")


def build(out: Path | None = None) -> Path:
    out = out or data_dir() / "dashboard.html"
    parts = [f"<h1>YouTube Automation Network</h1><p class=muted>Generado {time.strftime('%Y-%m-%d %H:%M')}</p>"]
    with db.connect() as con:
        usage = con.execute("SELECT * FROM api_usage ORDER BY day DESC LIMIT 10").fetchall()
        for slug in list_channels():
            ch = load_channel(slug)
            parts.append(f"<h2>{_e(ch.name)} <span class=muted>({_e(slug)} · {_e(ch.language)} · "
                         f"{_e(ch.get('format').get('kind'))})</span></h2>")
            pub = ch.get("publish")
            parts.append(f"<p>Publicación: {'<b class=ok>activada</b>' if pub.get('enabled') else '<b class=bad>desactivada</b>'}"
                         f" · privacidad por defecto <code>{_e(pub.get('default_privacy'))}</code></p>")
            rows = []
            for v in con.execute("SELECT * FROM videos WHERE channel=? ORDER BY created_at DESC LIMIT 30", (slug,)):
                rd = Path(v["run_dir"] or "")
                qa = json.loads((rd / "qa.json").read_text(encoding="utf-8")) if (rd / "qa.json").exists() else {}
                tts = json.loads((rd / "tts.json").read_text(encoding="utf-8")) if (rd / "tts.json").exists() else {}
                p = con.execute("SELECT youtube_id, status, privacy FROM publications WHERE video_id=?", (v["id"],)).fetchone()
                m = con.execute("SELECT SUM(views) v, AVG(avg_view_pct) pct, SUM(impressions) imp, AVG(ctr) ctr "
                                "FROM metrics WHERE youtube_id=?", (p["youtube_id"] if p else "",)).fetchone()
                stg = con.execute("SELECT stage,status FROM stages WHERE video_id=?", (v["id"],)).fetchall()
                failed = [s["stage"] for s in stg if s["status"] == "failed"]
                rows.append([
                    _e(v["id"]), _e(v["title"]), _e(v["status"]) + (f" <b class=bad>falló: {_e(','.join(failed))}</b>" if failed else ""),
                    ("<b class=ok>OK</b>" if qa.get("pass") else "<b class=bad>NO</b>" if qa else "—") +
                    (f" {qa.get('duration', 0):.0f}s" if qa else ""),
                    _e(tts.get("engine")) + (" (tu voz)" if tts.get("owner_voice") else ""),
                    _e(f"{p['status']} {p['privacy']} {p['youtube_id'] or ''}") if p else "—",
                    _e(m["v"]) if m and m["v"] is not None else "—",
                    f"{m['pct']:.1f}%" if m and m["pct"] else "—",
                    _e(m["imp"]) if m and m["imp"] else "—",
                    f"{m['ctr']:.2f}%" if m and m["ctr"] else "—"])
            parts.append(_table(["vídeo", "título", "estado", "QA", "voz", "publicación", "vistas", "% visto",
                                 "impresiones", "CTR"], rows) if rows else "<p class=muted>Sin vídeos.</p>")
            opps = con.execute("SELECT * FROM opportunities WHERE channel=? ORDER BY created_at DESC, score DESC LIMIT 10",
                               (slug,)).fetchall()
            orows = []
            for o in opps:
                f = json.loads(o["factors"] or "{}")
                orows.append([_e(o["id"]), _e(o["topic"]), f"<b>{_e(o['score'])}</b>",
                              f"{int(f.get('hypothesis_share', 0) * 100)}%", _e(o["status"])])
            parts.append("<p><b>Oportunidades</b></p>" + (_table(["id", "tema", "puntuación", "% hipótesis", "estado"], orows)
                                                       if orows else "<p class=muted>Sin investigación.</p>"))
            rep = sorted((data_dir() / "research" / slug).glob("*.json")) if (data_dir() / "research" / slug).exists() else []
            if rep:
                last = json.loads(rep[-1].read_text(encoding="utf-8"))
                crow = [[_e(c["name"]), "<b class=ok>OK</b>" if c.get("ok") else "<b class=bad>NO</b>",
                         _e(c.get("signals", c.get("reason", "")))] for c in last.get("collectors", [])]
                parts.append(f"<p><b>Fuentes en la última investigación</b> <span class=muted>{_e(rep[-1].name)}</span></p>"
                             + _table(["fuente", "estado", "señales / motivo"], crow))
    parts.append("<h2>Cuota de API (día del Pacífico)</h2>" +
                 (_table(["día", "API", "unidades"], [[_e(u["day"]), _e(u["api"]), _e(u["units"])] for u in usage])
                  if usage else "<p class=muted>Sin llamadas.</p>"))
    out.write_text(f"<!DOCTYPE html><html lang=es><meta charset=utf-8><title>YAN</title><style>{CSS}</style>"
                   f"<body>{''.join(parts)}</body></html>", encoding="utf-8")
    return out
