"""Planos generados por IA en ComfyUI (imagen fija -> animación) para YAN.

Solo librería estándar + FFmpeg. Se usa como motor opcional de planos:
si ComfyUI no está, falta un nodo, la licencia no vale o se agota el tiempo,
devuelve lo que haya conseguido (o nada) y el motor visual de siempre rellena.

Flujo por plano:
  plantilla still (p. ej. FLUX.1 schnell) -> PNG -> subir a ComfyUI
  plantilla video (p. ej. Wan 2.2 TI2V 5B, imagen a vídeo) -> MP4
  normalizar a 1080x1920 con FFmpeg

Las plantillas son workflows de ComfyUI en formato API con marcadores {{nombre}}.
Un valor que es exactamente "{{x}}" se sustituye con su tipo (int, float...);
dentro de un texto más largo se sustituye como texto.

Comprobación desde el PC:
  python -m yan.production.genclips --check  --config channels/tech-es/channel.toml
  python -m yan.production.genclips --demo   --config channels/tech-es/channel.toml
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import mimetypes
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("yan.genclips")

# Licencias que permiten monetizar. Todo lo demás se rechaza si commercial=true.
COMMERCIAL_OK = {"apache-2.0", "mit", "bsd-3-clause", "openrail-m", "cc-by-4.0", "cc0-1.0"}


class GenClipsError(RuntimeError):
    pass


# --------------------------------------------------------------------------- config
@dataclass
class GenClipsConfig:
    enabled: bool = False
    url: str = "http://127.0.0.1:8188"
    still_workflow: str = "workflows/still_flux_schnell.json"
    video_workflow: str = "workflows/i2v_wan22_5b.json"
    max_clips: int = 3
    width: int = 704           # múltiplos de 32; 9:16 aproximado
    height: int = 1280
    fps: int = 24
    clip_seconds: float = 5.0
    steps_still: int = 4
    steps_video: int = 20
    style: str = "cinematic, natural light, shallow depth of field, high detail"
    negative: str = "text, watermark, logo, blurry, deformed hands, extra fingers, low quality"
    timeout_per_clip: int = 900
    total_budget: int = 2700   # segundos máximos por vídeo
    min_vram_gb: float = 15.0
    commercial: bool = True
    models: dict[str, str] = field(default_factory=dict)  # fichero de modelo -> licencia
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_models_to_unload: list[str] = field(default_factory=list)
    out_width: int = 1080
    out_height: int = 1920

    @classmethod
    def from_dict(cls, d: dict[str, Any], base_dir: Path | None = None) -> "GenClipsConfig":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        cfg = cls(**known)
        if base_dir:
            for attr in ("still_workflow", "video_workflow"):
                p = Path(getattr(cfg, attr))
                # Prioridad: plantilla propia del canal; si no, la común del repositorio.
                if not p.is_absolute() and (base_dir / p).exists():
                    setattr(cfg, attr, str(base_dir / p))
        return cfg

    @classmethod
    def from_toml(cls, path: str | Path) -> "GenClipsConfig":
        import tomllib
        path = Path(path)
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(data.get("genclips", {}), base_dir=path.parent)


# --------------------------------------------------------------------------- plantillas
def load_template(path: str | Path) -> dict:
    wf = json.loads(Path(path).read_text(encoding="utf-8"))
    wf.pop("_comment", None)
    return wf


def fill_template(node: Any, values: dict[str, Any]) -> Any:
    if isinstance(node, dict):
        return {k: fill_template(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [fill_template(v, values) for v in node]
    if isinstance(node, str) and "{{" in node:
        s = node.strip()
        if s.startswith("{{") and s.endswith("}}") and s.count("{{") == 1:
            key = s[2:-2].strip()
            if key not in values:
                raise GenClipsError(f"La plantilla pide {{{{{key}}}}} y no hay valor")
            return values[key]
        out = node
        for k, v in values.items():
            out = out.replace("{{" + k + "}}", str(v))
        if "{{" in out:
            raise GenClipsError(f"Marcador sin valor en: {node!r}")
        return out
    return node


def template_models(wf: dict) -> set[str]:
    """Ficheros de modelo que usa un workflow (entradas *_name de los cargadores)."""
    found = set()
    for node in wf.values():
        for k, v in (node.get("inputs") or {}).items():
            if isinstance(v, str) and k.endswith("_name") and v.endswith((".safetensors", ".gguf", ".pt", ".pth", ".ckpt")):
                found.add(v)
    return found


def check_licenses(cfg: GenClipsConfig, workflows: list[dict]) -> list[str]:
    """Devuelve problemas. Vacía = se puede usar."""
    problems = []
    for wf in workflows:
        for model in sorted(template_models(wf)):
            lic = cfg.models.get(model, "unknown").lower()
            if cfg.commercial and lic not in COMMERCIAL_OK:
                problems.append(f"{model}: licencia '{lic}' no admitida para uso comercial")
    return problems


# --------------------------------------------------------------------------- cliente HTTP
class ComfyClient:
    def __init__(self, url: str, timeout: float = 30.0):
        self.url = url.rstrip("/")
        self.timeout = timeout
        self.client_id = uuid.uuid4().hex

    def _req(self, method: str, path: str, data: bytes | None = None,
             headers: dict | None = None, timeout: float | None = None) -> bytes:
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:800]
            raise GenClipsError(f"ComfyUI {method} {path} -> HTTP {e.code}: {body}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise GenClipsError(f"ComfyUI no responde en {self.url}: {e}") from None

    def _json(self, method: str, path: str, payload: Any = None) -> Any:
        data = None if payload is None else json.dumps(payload).encode()
        raw = self._req(method, path, data, {"Content-Type": "application/json"} if data else None)
        return json.loads(raw) if raw.strip() else {}

    def system_stats(self) -> dict:
        return self._json("GET", "/system_stats")

    def vram_gb(self) -> float:
        devs = self.system_stats().get("devices") or []
        return max((d.get("vram_total", 0) for d in devs), default=0) / 1024 ** 3

    def node_types(self) -> set[str]:
        return set(self._json("GET", "/object_info").keys())

    def model_files(self, folder: str) -> list[str]:
        try:
            return self._json("GET", f"/models/{folder}")
        except GenClipsError:
            return []

    def upload_image(self, path: Path) -> str:
        boundary = uuid.uuid4().hex
        ctype = mimetypes.guess_type(path.name)[0] or "image/png"
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{path.name}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n"
        ).encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        raw = self._req("POST", "/upload/image", body,
                        {"Content-Type": f"multipart/form-data; boundary={boundary}"})
        info = json.loads(raw)
        return f"{info['subfolder']}/{info['name']}" if info.get("subfolder") else info["name"]

    def submit(self, workflow: dict) -> str:
        res = self._json("POST", "/prompt", {"prompt": workflow, "client_id": self.client_id})
        if res.get("node_errors"):
            raise GenClipsError(f"Workflow rechazado: {json.dumps(res['node_errors'])[:800]}")
        return res["prompt_id"]

    def wait(self, prompt_id: str, timeout: float, poll: float = 2.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            hist = self._json("GET", f"/history/{prompt_id}")
            entry = hist.get(prompt_id)
            if entry:
                status = entry.get("status") or {}
                if status.get("status_str") == "error":
                    msgs = [m for m in status.get("messages", []) if m and m[0] == "execution_error"]
                    raise GenClipsError(f"Error de ejecución en ComfyUI: {json.dumps(msgs)[:800]}")
                if status.get("completed", True) and entry.get("outputs"):
                    return entry["outputs"]
            time.sleep(poll)
        self.interrupt()
        raise GenClipsError(f"Tiempo agotado ({timeout:.0f} s) esperando {prompt_id}")

    def interrupt(self) -> None:
        try:
            self._req("POST", "/interrupt", b"{}", {"Content-Type": "application/json"})
        except GenClipsError:
            pass

    def free(self) -> None:
        try:
            self._json("POST", "/free", {"unload_models": True, "free_memory": True})
        except GenClipsError as e:
            log.warning("No se pudo liberar la VRAM de ComfyUI: %s", e)

    def download(self, info: dict, dest: Path) -> Path:
        q = urllib.parse.urlencode({"filename": info["filename"], "subfolder": info.get("subfolder", ""),
                                    "type": info.get("type", "output")})
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self._req("GET", f"/view?{q}", timeout=300))
        return dest


def output_files(outputs: dict, exts: tuple[str, ...]) -> list[dict]:
    """Busca ficheros de salida en cualquier nodo y clave (images, gifs, videos...)."""
    found = []
    for node_out in outputs.values():
        for items in node_out.values():
            if isinstance(items, list):
                for it in items:
                    if isinstance(it, dict) and str(it.get("filename", "")).lower().endswith(exts):
                        found.append(it)
    return found


# --------------------------------------------------------------------------- turnos de GPU
def unload_ollama(url: str, models: list[str], timeout: float = 15) -> None:
    for m in models:
        try:
            req = urllib.request.Request(url.rstrip("/") + "/api/generate", method="POST",
                                         data=json.dumps({"model": m, "keep_alive": 0}).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=timeout).read()
            log.info("Ollama: descargado %s de la GPU", m)
        except Exception as e:  # Ollama apagado = GPU ya libre
            log.debug("Ollama no descargó %s: %s", m, e)


# --------------------------------------------------------------------------- planos
@dataclass
class Shot:
    text: str               # frase del guion que acompaña
    prompt: str             # descripción visual (mejor en inglés)
    seed: int = 0

    def key(self, cfg: GenClipsConfig, still_wf: dict, video_wf: dict) -> str:
        blob = json.dumps([self.prompt, self.seed, cfg.width, cfg.height, cfg.clip_seconds,
                           cfg.steps_still, cfg.steps_video, cfg.style, still_wf, video_wf], sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]


def shots_from_lines(lines: list[str], n: int, llm: Callable[[str], str] | None = None,
                     style_hint: str = "") -> list[Shot]:
    """Elige n frases repartidas por el guion y les asigna un prompt visual.

    llm(prompt)->texto es opcional (p. ej. Ollama). Sin él se usa la frase tal cual.
    """
    lines = [l.strip() for l in lines if l.strip()]
    if not lines or n <= 0:
        return []
    n = min(n, len(lines))
    idx = [round(i * (len(lines) - 1) / max(n - 1, 1)) for i in range(n)] if n > 1 else [0]
    chosen = [lines[i] for i in dict.fromkeys(idx)]
    prompts = list(chosen)
    if llm:
        ask = ("Write one English visual prompt (max 40 words) for an AI image of each line. "
               "No text, logos or real people's faces. Never name or depict real brands, products, consoles, "
               "games, game covers, boxes or packaging, or characters from existing franchises: describe "
               "generic, original scenes instead (e.g. 'a modern game controller', 'a neon-lit futuristic city'). "
               "Return a JSON list of strings, same order.\n"
               + json.dumps(chosen, ensure_ascii=False) + (f"\nStyle: {style_hint}" if style_hint else ""))
        try:
            raw = llm(ask)
            data = json.loads(raw[raw.index("["): raw.rindex("]") + 1])
            if isinstance(data, list) and len(data) == len(chosen) and all(isinstance(x, str) and x.strip() for x in data):
                prompts = [x.strip() for x in data]
        except Exception as e:
            log.warning("El LLM no dio prompts visuales válidos (%s); uso las frases", e)
    return [Shot(text=t, prompt=p, seed=int(hashlib.sha1(t.encode()).hexdigest()[:8], 16))
            for t, p in zip(chosen, prompts)]


def pick_scenes(specs: list[dict], scenes: list[dict], n: int) -> list[int]:
    """Escenas del motor visual que llevarán plano IA: solo las que admiten fondo (media_ok), nunca la
    línea de bucle (reutiliza el plano de la primera), siempre el gancho si se puede y el resto repartido."""
    cand = [i for i, (sp, sc) in enumerate(zip(specs, scenes))
            if sc.get("media_ok") and not sp.get("_loop") and not sp.get("_outro")]   # outro cards: no AI shot
    if n <= 0 or not cand:
        return []
    if n >= len(cand):
        return cand
    if n == 1:
        return cand[:1]
    return sorted({cand[round(k * (len(cand) - 1) / (n - 1))] for k in range(n)})


def shots_for_scenes(texts: list[str], queries: list[str], llm: Callable[[str], str] | None = None,
                     style_hint: str = "") -> list[Shot]:
    """Un Shot por escena, en el mismo orden. Prompt: el del LLM; si no hay, la búsqueda de stock de la
    escena (ya en inglés); si tampoco, la frase."""
    shots = shots_from_lines(texts, len(texts), llm, style_hint)
    if len(shots) != len(texts):                       # alguna frase vacía: sin LLM, alineado a mano
        shots = [Shot(t, t, int(hashlib.sha1(t.encode()).hexdigest()[:8], 16)) for t in texts]
    for sh, q in zip(shots, queries):
        if sh.prompt == sh.text and q:
            sh.prompt = q
    return shots


def normalize_clip(src: Path, dst: Path, w: int, h: int, fps: int, seconds: float | None = None) -> Path:
    """Escala y recorta a w x h, fps fijo, sin audio. Si seconds es mayor que el clip, congela el final."""
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps},setsar=1"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src)]
    if seconds:
        vf += f",tpad=stop_mode=clone:stop_duration={seconds}"
        cmd += ["-t", f"{seconds:.3f}"]
    cmd += ["-vf", vf, "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-pix_fmt", "yuv420p", str(dst)]
    subprocess.run(cmd, check=True)
    return dst


@dataclass
class ClipResult:
    shot: Shot
    path: Path | None
    error: str | None = None
    seconds: float = 0.0


def preflight(cfg: GenClipsConfig, client: ComfyClient | None = None) -> list[str]:
    """Problemas que impiden usar ComfyUI. Vacía = listo."""
    client = client or ComfyClient(cfg.url)
    problems: list[str] = []
    try:
        still_wf, video_wf = load_template(cfg.still_workflow), load_template(cfg.video_workflow)
    except (OSError, json.JSONDecodeError) as e:
        return [f"No se pueden leer las plantillas: {e}"]
    problems += check_licenses(cfg, [still_wf, video_wf])
    try:
        vram = client.vram_gb()
        if vram and vram < cfg.min_vram_gb:
            problems.append(f"VRAM {vram:.1f} GB < mínimo configurado {cfg.min_vram_gb} GB")
        types = client.node_types()
    except GenClipsError as e:
        return problems + [str(e)]
    for name, wf in (("still", still_wf), ("video", video_wf)):
        missing = sorted({n["class_type"] for n in wf.values()} - types)
        if missing:
            problems.append(f"Faltan nodos en ComfyUI ({name}): {', '.join(missing)}")
    available = set()
    for folder in ("checkpoints", "diffusion_models", "unet", "text_encoders", "clip", "vae"):
        available.update(client.model_files(folder))
    if available:
        for m in sorted(template_models(still_wf) | template_models(video_wf)):
            if m not in available:
                problems.append(f"Falta el modelo {m}")
    return problems


def generate_clips(shots: list[Shot], cfg: GenClipsConfig, workdir: Path,
                   client: ComfyClient | None = None) -> list[ClipResult]:
    """Genera un clip por plano. Nunca lanza: los fallos quedan en ClipResult.error."""
    workdir = Path(workdir)
    (workdir / "genclips").mkdir(parents=True, exist_ok=True)
    if not cfg.enabled:
        return [ClipResult(s, None, "genclips desactivado") for s in shots]
    client = client or ComfyClient(cfg.url)
    try:
        still_wf, video_wf = load_template(cfg.still_workflow), load_template(cfg.video_workflow)
    except (OSError, json.JSONDecodeError) as e:
        return [ClipResult(s, None, f"plantillas: {e}") for s in shots]
    lic = check_licenses(cfg, [still_wf, video_wf])
    if lic:
        log.error("genclips bloqueado por licencias: %s", "; ".join(lic))
        return [ClipResult(s, None, "licencia: " + "; ".join(lic)) for s in shots]
    try:
        client.system_stats()
    except GenClipsError as e:
        log.warning("ComfyUI no disponible, se usa el motor visual normal: %s", e)
        return [ClipResult(s, None, str(e)) for s in shots]

    unload_ollama(cfg.ollama_url, cfg.ollama_models_to_unload)
    frames = int(round(cfg.clip_seconds * cfg.fps)) // 4 * 4 + 1   # Wan/LTX: 4k+1 fotogramas
    started = time.monotonic()
    results: list[ClipResult] = []
    for i, shot in enumerate(shots[: cfg.max_clips]):
        key = shot.key(cfg, still_wf, video_wf)
        final = workdir / "genclips" / f"{i:02d}_{key}.mp4"
        if final.exists() and final.stat().st_size > 0:      # reanudable
            results.append(ClipResult(shot, final))
            continue
        left = cfg.total_budget - (time.monotonic() - started)
        if left < 60:
            results.append(ClipResult(shot, None, "presupuesto de tiempo agotado"))
            continue
        t0 = time.monotonic()
        try:
            values = {"prompt": f"{shot.prompt}, {cfg.style}".strip(", "), "negative": cfg.negative,
                      "seed": shot.seed, "width": cfg.width, "height": cfg.height,
                      "steps_still": cfg.steps_still, "steps_video": cfg.steps_video,
                      "frames": frames, "fps": cfg.fps, "prefix": f"yan/{key}"}
            pid = client.submit(fill_template(still_wf, values))
            imgs = output_files(client.wait(pid, min(cfg.timeout_per_clip, left)), (".png", ".jpg", ".webp"))
            if not imgs:
                raise GenClipsError("el workflow de imagen no devolvió ninguna imagen")
            still = client.download(imgs[0], workdir / "genclips" / f"{i:02d}_{key}.png")
            values["image"] = client.upload_image(still)
            left = cfg.total_budget - (time.monotonic() - started)
            pid = client.submit(fill_template(video_wf, values))
            vids = output_files(client.wait(pid, min(cfg.timeout_per_clip, max(left, 60))),
                                (".mp4", ".webm", ".mov", ".gif", ".webp"))
            vids = [v for v in vids if not v["filename"].lower().endswith(".webp")] or vids
            if not vids:
                raise GenClipsError("el workflow de vídeo no devolvió ningún vídeo")
            raw = client.download(vids[0], workdir / "genclips" / f"{i:02d}_{key}_raw{Path(vids[0]['filename']).suffix}")
            tmp = final.with_suffix(".part.mp4")
            normalize_clip(raw, tmp, cfg.out_width, cfg.out_height, 30)
            tmp.replace(final)
            results.append(ClipResult(shot, final, seconds=time.monotonic() - t0))
            log.info("Plano %d listo en %.0f s", i, time.monotonic() - t0)
        except (GenClipsError, subprocess.CalledProcessError, OSError, KeyError, ValueError) as e:
            log.warning("Plano %d falló: %s", i, e)
            results.append(ClipResult(shot, None, str(e), time.monotonic() - t0))
    client.free()   # deja la GPU libre para la voz y Ollama
    return results


# --------------------------------------------------------------------------- CLI
def _main() -> int:
    ap = argparse.ArgumentParser(prog="python -m yan.production.genclips")
    ap.add_argument("--config", required=True, help="channel.toml con sección [genclips]")
    ap.add_argument("--check", action="store_true", help="comprueba ComfyUI, nodos, modelos y licencias")
    ap.add_argument("--demo", action="store_true", help="genera 1 plano de prueba en data/genclips_demo")
    ap.add_argument("--prompt", default="an old lighthouse keeper finds a message in a bottle at sunset")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = GenClipsConfig.from_toml(a.config)
    probs = preflight(cfg)
    for p in probs:
        print("PROBLEMA:", p)
    if a.check:
        print("OK: ComfyUI listo para genclips" if not probs else f"{len(probs)} problema(s)")
        return 0 if not probs else 1
    if a.demo:
        if probs:
            return 1
        cfg.enabled, cfg.max_clips = True, 1
        res = generate_clips([Shot("demo", a.prompt, seed=1)], cfg, Path("data/genclips_demo"))
        r = res[0]
        print(f"OK {r.path} ({r.seconds:.0f} s)" if r.path else f"FALLO: {r.error}")
        return 0 if r.path else 1
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(_main())
