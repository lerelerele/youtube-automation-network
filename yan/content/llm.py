"""LLM providers.

  ollama   local, free. Default model in settings.toml (e.g. qwen2.5:14b-instruct / gemma3:12b).
  command  any CLI that reads a prompt on stdin and prints text (e.g. `claude -p`, `codex exec`).
           Free only if it rides a plan you already pay for; flagged as such in the run manifest.
  file     a pre-written JSON answer (a human or Claude wrote the script). Used for tests.
"""
from __future__ import annotations

import json
import logging
import re
import shlex
import subprocess
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)


def tune_for_long_script(cfg: dict, target_seconds: int) -> dict:
    """Raise the local context and output caps in memory so an ~8 min JSON script can finish.

    Does not write settings.toml. Short videos keep the configured window.
    """
    cfg = dict(cfg or {})
    if int(target_seconds or 0) >= 420:
        cfg["num_ctx"] = max(int(cfg.get("num_ctx") or 8192), 24576)
        cfg["num_predict"] = max(int(cfg.get("num_predict") or 0), 8192)
    return cfg


def long_writer(llm, installed=None):
    """The LLM that writes LONG scripts: [llm.long] in settings.toml over [llm] (model, num_ctx, think...).
    Shorts keep [llm]. Not configured, or that model is not installed: the normal writer."""
    cfg = getattr(llm, "cfg", None)
    over = (cfg or {}).get("long") if isinstance(cfg, dict) else None
    if not over or cfg.get("provider", "ollama") != "ollama" or not over.get("model"):
        return llm
    new = LLM({**{k: v for k, v in cfg.items() if k != "long"}, **over})
    try:
        names = (installed or new.installed)()
    except Exception as e:
        log.warning("no puedo consultar los modelos de Ollama (%s): escribe %s", str(e)[:120], cfg.get("model"))
        return llm
    if over["model"] not in names:
        log.warning("el modelo de vídeos largos %s no está instalado: escribe %s", over["model"], cfg.get("model"))
        return llm
    log.info("vídeo largo: escribe %s", over["model"])
    return new


class LLM:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.provider = cfg.get("provider", "ollama")

    def complete(self, prompt: str, system: str = "", json_mode: bool = True) -> str:
        if self.provider == "ollama":
            return self._ollama(prompt, system, json_mode)
        if self.provider == "command":
            return self._command(prompt, system)
        if self.provider == "file":
            return Path(self.cfg["path"]).read_text(encoding="utf-8")
        raise ValueError(f"unknown LLM provider {self.provider}")

    def _ollama_body(self, prompt, system, json_mode):
        options = {"temperature": float(self.cfg.get("temperature", 0.7)),
                   "num_ctx": int(self.cfg.get("num_ctx", 8192))}
        if self.cfg.get("num_predict"):
            options["num_predict"] = int(self.cfg["num_predict"])
        options.update(self.cfg.get("options") or {})      # anything else Ollama takes (num_batch, presence_penalty...)
        body = {"model": self.cfg.get("model", "qwen2.5:14b-instruct"), "stream": False,
                "keep_alive": self.cfg.get("keep_alive", 0),
                "messages": ([{"role": "system", "content": system}] if system else [])
                + [{"role": "user", "content": prompt}],
                "options": options}
        if self.cfg.get("think") is not None:      # reasoning models: false, or they spend the answer thinking
            body["think"] = self.cfg["think"]
        if json_mode:
            body["format"] = "json"
        return body

    def _url(self) -> str:
        return self.cfg.get("base_url", "http://127.0.0.1:11434").rstrip("/")

    def installed(self) -> list[str]:
        with urllib.request.urlopen(self._url() + "/api/tags", timeout=10) as r:
            return [m.get("name", "") for m in json.loads(r.read()).get("models", [])]

    def unload(self) -> None:
        """Free the GPU for the voice and image models (only needed when keep_alive is not 0)."""
        if self.provider != "ollama" or not self.cfg.get("keep_alive"):
            return
        body = json.dumps({"model": self.cfg.get("model"), "keep_alive": 0}).encode()
        req = urllib.request.Request(self._url() + "/api/generate", data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                r.read()
        except Exception as e:
            log.warning("no he podido descargar %s de la GPU: %s", self.cfg.get("model"), str(e)[:120])

    def _ollama(self, prompt, system, json_mode):
        # keep_alive 0: unload the model right after answering so the GPU is free for the voice model
        body = self._ollama_body(prompt, system, json_mode)
        url = self.cfg.get("base_url", "http://127.0.0.1:11434").rstrip("/") + "/api/chat"
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=int(self.cfg.get("timeout", 600))) as r:
            return json.loads(r.read())["message"]["content"]

    def _command(self, prompt, system):
        cmd = shlex.split(self.cfg["command"], posix=False)
        r = subprocess.run(cmd, input=(system + "\n\n" + prompt).strip(), capture_output=True, text=True,
                           encoding="utf-8", timeout=int(self.cfg.get("timeout", 900)))
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-1000:])
        return r.stdout


def extract_json(text: str):
    """Parse the first JSON object in a model answer (tolerates ``` fences and prose)."""
    try:  # Ollama's JSON mode answers with the bare object
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    text = re.sub(r"```(?:json)?", "", text)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in answer")
    depth, in_str, esc = 0, False, False
    for i, c in enumerate(text[start:], start):
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    raise ValueError("unterminated JSON object")
