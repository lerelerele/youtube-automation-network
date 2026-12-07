"""ElevenLabs (PAID: every character consumes credits of the owner's plan). Opt-in only.

Uses the owner's own voice in his ElevenLabs account, found by NAME, so no ID has to be copied:

    channel.toml [voice]
        engines = ["elevenlabs", ...]
        elevenlabs_voice = "Álvaro Sereno"        # name as it appears in ElevenLabs (prefix is enough)
        elevenlabs_model = "eleven_v4"
        elevenlabs_max_chars_per_day = 15000      # hard daily cap across all channels (0 = no cap)
    environment
        ELEVENLABS_API_KEY                        # setx ELEVENLABS_API_KEY "..."  (never in a file)

What it does per line
  * sends the WRITTEN line (ElevenLabs reads numbers, % and acronyms itself; our spoken respellings
    such as «cáunterpoint» would only confuse it). `elevenlabs_text = "spoken"` sends the normalised form.
  * asks for audio WITH character timestamps, so captions are exact without Whisper.
  * before the first line, checks the credits left in the account and the daily cap; it refuses to
    start a video it could not finish instead of leaving one half-voiced.
"""
from __future__ import annotations

import base64
import json
import os
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

from .base import Chunk, TTSEngine, write_wav

API = "https://api.elevenlabs.io"
SR = 24000


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").lower()
    return " ".join("".join(c for c in s if not unicodedata.combining(c)).split())


class ElevenLabsError(RuntimeError):
    pass


class ElevenLabsTTS(TTSEngine):
    name = "elevenlabs"
    owner_voice = True
    _voice_cache: dict[str, str] = {}

    # ------------------------------------------------------------------ http
    def _key(self) -> str:
        return os.environ.get("ELEVENLABS_API_KEY", "").strip()

    def _call(self, method: str, path: str, body: dict | None = None, timeout: int = 120, tries: int = 4):
        url = API + path
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(tries):
            req = urllib.request.Request(url, data=data, method=method, headers={
                "xi-api-key": self._key(), "Content-Type": "application/json", "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                detail = e.read()[:600].decode("utf-8", "replace")
                if e.code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                    time.sleep(min(60, 4 * 2 ** attempt))
                    continue
                if e.code == 401:
                    raise ElevenLabsError("ElevenLabs rejected the API key (401). Check ELEVENLABS_API_KEY") from None
                raise ElevenLabsError(f"ElevenLabs HTTP {e.code}: {detail}") from None
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < tries - 1:
                    time.sleep(min(60, 4 * 2 ** attempt))
                    continue
                raise ElevenLabsError(f"ElevenLabs unreachable: {e}") from None

    # ------------------------------------------------------------------ setup
    def voice_id(self) -> str:
        if self.cfg.get("elevenlabs_voice_id"):
            vid = self.cfg["elevenlabs_voice_id"]
            owner = self.cfg.get("elevenlabs_library_owner")   # Voice Library voice: add it to this account once
            if owner and vid not in self._voice_cache:
                try:
                    self._call("GET", f"/v1/voices/{vid}", timeout=30, tries=2)
                except ElevenLabsError:
                    name = self.cfg.get("elevenlabs_voice") or "Voz de la fábrica"
                    r = self._call("POST", f"/v1/voices/add/{owner}/{vid}", body={"new_name": name}, timeout=60, tries=2)
                    vid = r.get("voice_id") or vid
                self._voice_cache[self.cfg["elevenlabs_voice_id"]] = vid
            return self._voice_cache.get(self.cfg["elevenlabs_voice_id"], vid)
        name = self.cfg.get("elevenlabs_voice", "")
        if name in self._voice_cache:
            return self._voice_cache[name]
        voices = self._call("GET", "/v1/voices", timeout=60).get("voices", [])
        want = _fold(name)
        exact = [v for v in voices if _fold(v.get("name")) == want]
        pref = [v for v in voices if _fold(v.get("name")).startswith(want)]
        hits = exact or pref
        if not hits:
            mine = ", ".join(sorted(v.get("name", "") for v in voices if v.get("category") != "premade"))
            raise ElevenLabsError(f"no voice called '{name}' in this ElevenLabs account. Your voices: {mine or 'none'}")
        if len(hits) > 1 and not exact:
            # several voices start with the name ("Álvaro Sereno - Voz cálida y grave", ...): prefer the owner's own
            own = [v for v in hits if v.get("category") in ("cloned", "professional", "generated")]
            hits = own or hits
        self._voice_cache[name] = hits[0]["voice_id"]
        self.picked_name = hits[0].get("name")
        return hits[0]["voice_id"]

    def available(self):
        if not self._key():
            return False, "no ELEVENLABS_API_KEY (paid service; optional)"
        if not (self.cfg.get("elevenlabs_voice_id") or self.cfg.get("elevenlabs_voice")):
            return False, "set voice.elevenlabs_voice (the name of your voice in ElevenLabs)"
        try:
            self.voice_id()
        except ElevenLabsError as e:
            return False, str(e)[:300]
        return True, "ok (PAID: consumes ElevenLabs credits)"

    def credits_left(self) -> int | None:
        try:
            s = self._call("GET", "/v1/user/subscription", timeout=30, tries=2)
            return int(s["character_limit"]) - int(s["character_count"])
        except (ElevenLabsError, KeyError, TypeError, ValueError):
            return None                      # restricted keys may not read the subscription: rely on the daily cap

    def check_budget(self, chars: int):
        from ... import db
        cap = int(self.cfg.get("elevenlabs_max_chars_per_day", 15000))
        if cap:
            with db.connect() as con:
                used = db.usage_today(con, "elevenlabs_chars")
            if used + chars > cap:
                raise ElevenLabsError(f"daily ElevenLabs cap reached: {used} + {chars} > {cap} characters "
                                      "(voice.elevenlabs_max_chars_per_day)")
        left = self.credits_left()
        if left is not None and left < chars:
            raise ElevenLabsError(f"not enough ElevenLabs credits: {left} left, this video needs {chars}")

    # ------------------------------------------------------------------ synthesis
    def body(self, text: str) -> dict:
        b = {"text": text, "model_id": self.cfg.get("elevenlabs_model", "eleven_v4"),
             "voice_settings": {"stability": float(self.cfg.get("elevenlabs_stability", 0.5)),
                                "similarity_boost": float(self.cfg.get("elevenlabs_similarity", 0.75)),
                                "style": float(self.cfg.get("elevenlabs_style", 0.0)),
                                "use_speaker_boost": True}}
        if self.cfg.get("language"):
            b["language_code"] = self.cfg["language"]
        return b

    def tts(self, text: str, prev: str = "", nxt: str = "") -> tuple[np.ndarray, list[dict]]:
        b = self.body(text)
        if prev:
            b["previous_text"] = prev[-300:]         # keeps intonation continuous from line to line
        if nxt:
            b["next_text"] = nxt[:300]
        path = f"/v1/text-to-speech/{self.voice_id()}/with-timestamps?output_format=pcm_24000"
        try:
            r = self._call("POST", path, b)
        except ElevenLabsError as e:
            if "language_code" in str(e) or "previous_text" in str(e) or "next_text" in str(e):
                for k in ("language_code", "previous_text", "next_text"):   # model does not take these: drop them
                    b.pop(k, None)
                r = self._call("POST", path, b)
            else:
                raise
        pcm = np.frombuffer(base64.b64decode(r["audio_base64"]), dtype=np.int16).astype(np.float32) / 32768
        al = r.get("normalized_alignment") or r.get("alignment") or {}
        return pcm, words_from_alignment(al)

    def synth_batch(self, texts: list[str], outdir: Path, display: list[str] | None = None) -> list[Chunk]:
        from ... import db
        display = display or texts
        send = texts if self.cfg.get("elevenlabs_text") == "spoken" else display
        self.check_budget(sum(len(t) for t in send))
        outdir.mkdir(parents=True, exist_ok=True)
        out = []
        for i, (t, d) in enumerate(zip(send, display)):
            pcm, words = self.tts(t, send[i - 1] if i else "", send[i + 1] if i + 1 < len(send) else "")
            with db.connect() as con:
                db.add_usage(con, "elevenlabs_chars", len(t))
            pcm, off = trim(pcm, SR)
            words = [{"w": w["w"], "start": max(0.0, w["start"] - off), "end": max(0.0, w["end"] - off)} for w in words]
            p = outdir / f"chunk_{i:03d}.wav"
            dur = write_wav(p, pcm, SR)
            out.append(Chunk(d, p, dur, {"spoken": t, "words": words, "engine_voice": getattr(self, "picked_name", None),
                                         "asr": "not needed: ElevenLabs returns word timings"}))
        return out

    def synth(self, text: str, out: Path) -> Chunk:
        c = self.synth_batch([text], out.parent / (out.stem + "_el"))[0]
        c.path.replace(out)
        return Chunk(text, out, c.duration, c.meta)


def trim(x: np.ndarray, sr: int, thresh: float = 0.01, pad: float = 0.04) -> tuple[np.ndarray, float]:
    idx = np.where(np.abs(x) > thresh)[0]
    if len(idx) == 0:
        return x, 0.0
    a = max(0, idx[0] - int(pad * sr))
    return x[a: min(len(x), idx[-1] + int(pad * sr))], a / sr


def words_from_alignment(al: dict) -> list[dict]:
    """Character timings -> word timings ({"w", "start", "end"}), the format the caption aligner uses."""
    chars = al.get("characters") or []
    st, en = al.get("character_start_times_seconds") or [], al.get("character_end_times_seconds") or []
    words, cur, a, b = [], "", None, None
    for c, s, e in zip(chars, st, en):
        if c.isspace():
            if cur:
                words.append({"w": cur, "start": a, "end": b})
            cur, a = "", None
            continue
        if a is None:
            a = float(s)
        cur += c
        b = float(e)
    if cur:
        words.append({"w": cur, "start": a, "end": b})
    return words
