"""E-mail when a video is finished. Free: your own Gmail (or any SMTP) sends it to you.

Setup on Windows (once, then open a NEW window):
    setx YAN_SMTP_USER "tu_cuenta@gmail.com"
    setx YAN_SMTP_PASSWORD "abcd efgh ijkl mnop"     # Gmail APP PASSWORD, not your normal password
    setx YAN_NOTIFY_TO "donde_quieres_recibirlo@..." # optional; default = YAN_SMTP_USER
Test:  python -m yan test-email

settings.toml (optional):
    [notify]
    email = true
    smtp_host = "smtp.gmail.com"
    smtp_port = 465
    attach_video = true          # the .mp4 goes attached when it fits
    max_attach_mb = 20           # Gmail accepts up to 25 MB per message

The credentials live only in environment variables, never in a file of the project. A failed e-mail is
logged and never stops production.
"""
from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

from .config import settings


def cfg() -> dict:
    c = {"email": True, "smtp_host": "smtp.gmail.com", "smtp_port": 465, "attach_video": True, "max_attach_mb": 20}
    c.update(settings().get("notify", {}) or {})
    c["user"] = os.environ.get("YAN_SMTP_USER", "").strip()
    c["password"] = os.environ.get("YAN_SMTP_PASSWORD", "").replace(" ", "").strip()
    c["to"] = os.environ.get("YAN_NOTIFY_TO", "").strip() or c["user"]
    return c


def enabled() -> tuple[bool, str]:
    c = cfg()
    if not c["email"]:
        return False, "disabled in settings.toml [notify] email = false"
    if not (c["user"] and c["password"]):
        return False, "set YAN_SMTP_USER and YAN_SMTP_PASSWORD (Gmail app password)"
    return True, "ok"


def send(subject: str, body: str, attachments: list[Path] | None = None, smtp_factory=None) -> str:
    c = cfg()
    ok, why = enabled()
    if not ok:
        raise RuntimeError(why)
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = c["user"], c["to"], subject
    msg.set_content(body)
    attached = []
    for p in attachments or []:
        p = Path(p)
        if p.exists() and p.stat().st_size <= float(c["max_attach_mb"]) * 1024 * 1024:
            kind = ("video", "mp4") if p.suffix.lower() == ".mp4" else ("text", "plain")
            msg.add_attachment(p.read_bytes(), maintype=kind[0], subtype=kind[1], filename=p.name)
            attached.append(p.name)
    factory = smtp_factory or (lambda: smtplib.SMTP_SSL(c["smtp_host"], int(c["smtp_port"]),
                                                        context=ssl.create_default_context(), timeout=60))
    with factory() as s:
        s.login(c["user"], c["password"])
        s.send_message(msg)
    return c["to"] + (f" (adjuntos: {', '.join(attached)})" if attached else "")


def video_ready(channel_slug: str, export_info: dict, smtp_factory=None) -> str | None:
    """Mail the finished video: subject = title, body = the .txt (title, description, tags, notes)."""
    if not enabled()[0]:
        return None
    mp4 = Path(export_info["file"])
    txt = mp4.with_suffix(".txt")
    body = txt.read_text(encoding="utf-8-sig") if txt.exists() else ""
    title = next((ln for ln in body.splitlines()[1:2]), mp4.stem)
    body = f"Vídeo terminado en el canal {channel_slug}.\nArchivo: {mp4}\n\n" + body
    att = [mp4] if cfg()["attach_video"] else []
    return send(f"[YAN · {channel_slug}] {title}", body, att, smtp_factory)
