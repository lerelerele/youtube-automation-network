"""python -m yan <command>

  doctor                         check tools, models, keys (nothing is downloaded)
  channels                       list configured channels
  research  -c SLUG [--manual F] [--mock]   collect signals and score opportunities
  make      -c SLUG [--opportunity ID | --video ID] [--llm-file F] [--force-from STAGE]   --video: re-render that video
  publish   -c SLUG --video ID [--real] [--privacy private] [--publish-at ISO]
  run       -c SLUG              research -> select -> make -> publish (if enabled) ; for the scheduler
  stats     -c SLUG              YouTube Analytics + Reporting API (impressions/CTR) + comparison report
  analytics sync [-c SLUG] [--days 28] [--force] [--include-private] [--init-reporting-job] [--diagnose]
  analytics report [-c SLUG] [--format md|csv|both] [--out PATH] [--min-samples 5]
  status                         recent videos and stage states
  voice-prep -c SLUG FILE [FILE...]   pick the best 12-20 s of your recordings -> voice/reference.wav
  localize  -c TARGET --from SRC --video ID [--llm-file F]   same video for another channel/language
  derive-shorts -c SHORTS --from LONG --video ID [--n 3]   Shorts from a long video's script
  retention -c SLUG --video ID --csv STUDIO_EXPORT.csv     hook leak, cliffs and what was said there
  dashboard                      write data/dashboard.html
  say       -c SLUG "texto"      show how a sentence will be SPOKEN (numbers, acronyms, lexicon) and synthesise it
  compare-voices -c SLUG         same test sentences with every voice engine/preset -> data/voice_tests/.../index.html
  factory   [-c SLUG[,SLUG]] [--once] [--max N]  produce videos non-stop and export them (see yan/factory.py)
  test-email                     send a test e-mail (see yan/notify.py)
  youtube-login [-c SLUG]        one-time OAuth login for uploads (opens the browser, saves token.json)
  tiktok auth                    one-time TikTok Login Kit (browser + PKCE, saves secrets/tiktok/token.json)
  tiktok upload VIDEO_ID [--dry-run]   prepare / send a Short as a TikTok inbox DRAFT (default: dry-run, no upload)
  tiktok status [VIDEO_ID] [--refresh]  show stored draft status; --refresh polls TikTok (does not upload)
  stop                           ask a running factory to stop after the current video
  export    [-c SLUG]            copy finished videos to the clean output folder, named after their topic
  feedback                       read your listos/ folders and YouTube views now; show what was learned
  report    [-c SLUG[,SLUG]] [--json]   per channel/niche: videos made, exported, uploaded, views (read-only)
  lexicon-learn -c SLUG [--words A,B] [--seed] [--dry]   try respellings of words the voice says wrong
                                 (pending ones from data/lexicon_review.jsonl by default) and keep the winners
  teaser    -c SLUG (--opportunity ID | --video BASE) [--llm-file F] [--force-from script]
                                 ~20 s vertical Short + 16:9 long video with the whole story (see yan/teaser.py)
  guia      -c SLUG CARPETA [--subir]   episode of a guided series from YOUR clips + nota.txt (see yan/guide.py);
                                 without --subir it stays in listos/ for review
  secuelas  -c SLUG [--n 3] [--dry]   second parts of the channel's own hits -> opportunities the factory picks first
  teaser-link -c SLUG TEASER_ID [--url URL]   put the long video's link in the teaser's description
  repair    -c SLUG --video ID   re-run only the stages a failed QA points at
"""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from pathlib import Path

from . import db, pipeline
from .config import ROOT, list_channels, load_channel, settings


def doctor():
    import importlib.util as iu
    rows = []
    for tool in ("ffmpeg", "ffprobe", "ollama"):
        rows.append((tool, bool(shutil.which(tool)), shutil.which(tool) or "not on PATH"))
    for mod in ("yt_dlp", "PIL", "numpy", "num2words", "kokoro_onnx", "espeakng_loader", "googleapiclient",
                "google_auth_oauthlib"):
        rows.append((f"py:{mod}", iu.find_spec(mod) is not None, ""))
    st = settings()
    l30 = Path(st.get("research", {}).get("last30days_dir", "vendor/last30days-skill"))
    l30 = l30 if l30.is_absolute() else ROOT / l30
    rows.append(("last30days checkout", (l30 / "skills").exists(), str(l30)))
    import os
    rows.append(("YAN_YT_API_KEY", bool(os.environ.get("YAN_YT_API_KEY")), "free key for research"))
    for slug in list_channels():
        ch = load_channel(slug)
        from .production.tts import ENGINES
        for name in ch.get("voice", "engines", []):
            ok, why = ENGINES[name](ch.voice_cfg()).available()
            rows.append((f"{slug}:tts:{name}", ok, why))
        if any(n in ("owner_voice", "chatterbox", "qwen") for n in ch.get("voice", "engines", [])):
            vc = ch.voice_cfg()
            py = vc.get("owner_voice_python") if "owner_voice" in ch.get("voice", "engines", []) else (vc.get("tts_python") or vc.get("qwen_python"))
            ok = False
            if py and vc["verify"].get("enabled"):
                import subprocess
                try:
                    ok = subprocess.run([py, "-c", "import transformers, num2words"], capture_output=True, timeout=120).returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    ok = False
            rows.append((f"{slug}:pronunciation check", ok, "Whisper verification in the voice venv (pip install num2words there)"))
        rows.append((f"{slug}:oauth client_secret", (ch.secrets_dir / "client_secret.json").exists(),
                     str(ch.secrets_dir)))
    for name, ok, info in rows:
        print(f"  {'OK ' if ok else '-- '} {name:<34} {info}")


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="yan", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd")
    ap.add_argument("-c", "--channel")
    ap.add_argument("--manual")
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--opportunity", type=int)
    ap.add_argument("--llm-file")
    ap.add_argument("--force-from")
    ap.add_argument("--video")
    ap.add_argument("--real", action="store_true", help="really upload (default is a dry run)")
    ap.add_argument("--privacy")
    ap.add_argument("--publish-at")
    ap.add_argument("--from", dest="src")
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--once", action="store_true", help="factory: make one video and stop")
    ap.add_argument("--max", type=int, default=0, help="factory: stop after N videos (0 = never)")
    ap.add_argument("--csv")
    ap.add_argument("--engine", help="say: use this voice engine instead of the channel's first one")
    ap.add_argument("--json", action="store_true", help="report: JSON output")
    ap.add_argument("--words", help="lexicon-learn: comma-separated words")
    ap.add_argument("--seed", action="store_true", help="lexicon-learn: common brands found in the scripts")
    ap.add_argument("--dry", action="store_true", help="lexicon-learn: test only, do not write the lexicon")
    ap.add_argument("--dry-run", action="store_true", help="tiktok upload: plan the draft, do not call the API")
    ap.add_argument("--refresh", action="store_true", help="tiktok status: poll TikTok for the latest draft status")
    ap.add_argument("--url", help="teaser-link: URL of the long video")
    ap.add_argument("--days", type=int, default=28, help="analytics sync: lookback days")
    ap.add_argument("--force", action="store_true", help="analytics sync: re-sync videos already synced today")
    ap.add_argument("--include-private", action="store_true", help="analytics sync: also query private videos")
    ap.add_argument("--init-reporting-job", action="store_true", help="analytics sync: create Reporting API reach job if missing")
    ap.add_argument("--diagnose", action="store_true", help="analytics sync: check OAuth scopes and APIs only")
    ap.add_argument("--format", default="both", choices=("md", "csv", "both"), help="analytics report: output format")
    ap.add_argument("--out", help="analytics report: output path")
    ap.add_argument("--min-samples", type=int, help="analytics report: min group sample size")
    ap.add_argument("--subir", action="store_true", help="guia: put the episode in the upload queue")
    ap.add_argument("files", nargs="*")
    a = ap.parse_args(argv)

    if a.cmd == "doctor":
        return doctor()
    if a.cmd == "channels":
        for s in list_channels():
            c = load_channel(s)
            print(f"{s:<16} {c.language}  {c.name}  — {c.get('channel', 'niche')}")
        return
    if a.cmd == "dashboard":
        from .analytics.dashboard import build
        print(build())
        return
    if a.cmd == "status":
        with db.connect() as con:
            for v in con.execute("SELECT * FROM videos ORDER BY created_at DESC LIMIT 20"):
                st = con.execute("SELECT stage,status FROM stages WHERE video_id=?", (v["id"],)).fetchall()
                print(v["id"], v["channel"], v["status"], v["title"] or "", " ".join(f"{s['stage']}:{s['status']}" for s in st))
        return

    if a.cmd == "tiktok":
        from .publish import tiktok as tt
        sub = a.files[0] if a.files else ""
        if sub == "auth":
            print(json.dumps(tt.auth(), ensure_ascii=False, indent=1))
            return 0
        if sub == "status":
            vid = a.video or (a.files[1] if len(a.files) > 1 else None)
            rows = tt.list_statuses(vid, refresh=a.refresh)
            print(json.dumps(rows, ensure_ascii=False, indent=1, default=str))
            return 0
        if sub == "upload":
            vid = a.video or (a.files[1] if len(a.files) > 1 else None)
            if not vid:
                ap.error("tiktok upload requiere un video_id")
            if a.channel:
                ch = load_channel(a.channel)
            else:
                with db.connect() as con:
                    row = con.execute("SELECT channel FROM videos WHERE id=?", (vid,)).fetchone()
                if not row:
                    sys.exit(f"vídeo desconocido: {vid} (pasa -c SLUG)")
                ch = load_channel(row["channel"])
            dry = True if (a.dry_run or a.dry or not a.real) else False
            if not dry:
                print("AVISO: subida real a TikTok en modo borrador (inbox). No se publica solo.")
            print(json.dumps(tt.upload_draft(ch, vid, dry_run=dry, force=a.force),
                             ensure_ascii=False, indent=1, default=str))
            return 0
        ap.error("tiktok: usa auth, upload <video_id> o status")
    if a.cmd == "factory":
        from . import factory
        slugs = [x.strip() for x in a.channel.split(",") if x.strip()] if a.channel else None
        n = factory.run(slugs, once=a.once, limit=a.max)
        print(f"videos made in this session: {n}")
        return
    if a.cmd == "test-email":
        from . import notify
        ok, why = notify.enabled()
        if not ok:
            print("email not configured:", why)
            return
        print("sent to", notify.send("[YAN] Prueba de email", "Si lees esto, la fábrica podrá avisarte de cada vídeo terminado."))
        return
    if a.cmd == "analytics":
        sub = a.files[0] if a.files else "report"
        slugs = [x.strip() for x in a.channel.split(",") if x.strip()] if a.channel else None
        if sub == "sync":
            from .analytics import sync as an_sync
            if a.diagnose:
                ch_d = load_channel(slugs[0]) if slugs else None
                print(json.dumps(an_sync.diagnose_access(ch_d), ensure_ascii=False, indent=2))
                return 0
            out = an_sync.sync(
                slugs,
                days=a.days,
                force=a.force,
                include_private=a.include_private,
                init_reporting_job=a.init_reporting_job,
            )
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        if sub == "report":
            from .analytics import report as an_rep
            res = an_rep.write_report(
                slugs,
                fmt=a.format,
                out=Path(a.out) if a.out else None,
                min_samples=a.min_samples,
            )
            print(res["markdown"])
            print("Archivos:", ", ".join(res["files"]))
            return 0
        ap.error(f"unknown analytics subcommand {sub!r} (use sync or report)")
    if a.cmd == "feedback":
        from .analytics import feedback
        out = feedback.refresh(force=True)
        yt = out.get("youtube") or {}
        print("YouTube:", f"{yt.get('uploads')} subidas, {yt.get('matched')} emparejadas" if yt.get("ok") else yt.get("reason"))
        print(feedback.report())
        return 0
    if a.cmd == "youtube-login":
        # one-time OAuth: opens the browser, saves token.json in the (shared) secrets folder
        from googleapiclient.discovery import build
        from .publish.youtube import credentials
        ch = load_channel(a.channel or list_channels()[0])
        yt = build("youtube", "v3", credentials=credentials(ch, interactive=True), cache_discovery=False)
        me = yt.channels().list(part="id,snippet", mine=True).execute()["items"][0]
        want = ch.get("publish", "channel_id")
        print(f"sesión iniciada como {me['snippet']['title']} ({me['id']}) -> {ch.secrets_dir / 'token.json'}")
        if not want:     # 07-12-2026: new channel per topic -> the first login fills channel_id in channel.toml
            others = {s: load_channel(s).get("publish", "channel_id") for s in list_channels() if s != ch.slug}
            taken = [s for s, cid in others.items() if cid == me["id"]]
            if taken:
                (ch.secrets_dir / "token.json").unlink(missing_ok=True)
                print(f"ERROR: «{me['snippet']['title']}» ya es el canal de {', '.join(taken)}. Sesión borrada: "
                      f"repite y elige el canal NUEVO de {ch.slug}.")
                return 1
            import re as _re
            f = ch.dir / "channel.toml"
            txt = f.read_text(encoding="utf-8")
            txt2 = _re.sub(r'(?m)^channel_id\s*=\s*""', f'channel_id = "{me["id"]}"', txt, count=1)
            if txt2 != txt:
                f.write_text(txt2, encoding="utf-8")
                print(f"channel.toml de {ch.slug}: channel_id = {me['id']} ({me['snippet']['title']})")
                return 0
        if me["id"] != want:     # 07-12-2026: never keep a login for the wrong channel
            (ch.secrets_dir / "token.json").unlink(missing_ok=True)
            print(f"ERROR: has elegido «{me['snippet']['title']}», pero {ch.slug} es el canal {want!r}. "
                  f"Sesión borrada: repite y elige el canal correcto.")
            return 1
        print("coincide con channel.toml")
        return 0
    if a.cmd == "stop":
        from . import factory
        print("stop requested:", factory.request_stop())
        return
    if a.cmd == "export":
        from . import export
        for e in export.export_pending([a.channel] if a.channel else None):
            print(e.get("file") or f"{e['video_id']}: {e['error']}")
        print("folder:", export.export_root())
        return

    if a.cmd == "report":
        from . import report
        print(report.main([x.strip() for x in a.channel.split(",") if x.strip()] if a.channel else None, a.json))
        return 0
    if a.cmd == "lexicon-learn":
        from .production.tts import lexicon_learn as ll
        ch = load_channel(a.channel or (settings().get("factory", {}).get("channels") or list_channels())[0])
        if a.words:
            words = [w.strip() for w in a.words.split(",") if w.strip()]
        elif a.seed:
            found = set(ll.brands_in_scripts())
            words = [w for w in ll.SEED_BRANDS if w in found or w.lower() in {x.lower() for x in found}] or ll.SEED_BRANDS
        else:
            words = ll.pending(ch.language)
        if not words:
            print("no words to learn (review file empty); use --words or --seed")
            return 0
        print("learning:", ", ".join(words))
        for r in ll.learn(words, ch.voice_cfg(), ch.language, write=not a.dry):
            tried = ", ".join(f"{t['spoken']}={t['score']}{'*' if t['ok'] else ''}" for t in r["tried"])
            print(f"  {r['word']:<14} -> {r['winner'] or 'NINGUNA'}   (actual: {r['current']})   [{tried}]")
        return 0

    ch = load_channel(a.channel)
    if a.cmd == "research":
        for o in pipeline.research(ch, Path(a.manual) if a.manual else None, a.mock):
            print(o["explain"], f"\n  -> opportunity id {o['id']} [{o['status']}]\n")
    elif a.cmd == "make":
        with db.connect() as con:
            if a.opportunity:
                opp = dict(con.execute("SELECT * FROM opportunities WHERE id=? AND channel=?",
                                       (a.opportunity, ch.slug)).fetchone())
            else:
                opp = None
        llm = {"provider": "file", "path": a.llm_file} if a.llm_file else None
        if a.video and not a.opportunity:   # re-render an existing video: same topic as when it was made
            f = pipeline.data_dir() / "runs" / ch.slug / a.video / "opportunity.json"
            if not f.exists():
                sys.exit(f"{a.video}: no such video for {ch.slug} (see data/runs/{ch.slug}/)")
            with db.connect() as con:
                row = con.execute("SELECT * FROM opportunities WHERE id=? AND channel=?",
                                  (json.loads(f.read_text(encoding="utf-8")).get("id"), ch.slug)).fetchone()
            opp = dict(row) if row else json.loads(f.read_text(encoding="utf-8"))
        opp = opp or pipeline.select(ch)
        if not opp:
            sys.exit("no opportunity above the channel's min score; run research first")
        run = pipeline.make(ch, opp, llm, video_id=a.video, force_from=a.force_from)
        print(json.dumps(run.manifest, ensure_ascii=False, indent=1))
        print("video:", run.dir / "final.mp4")
    elif a.cmd == "publish":
        print(json.dumps(pipeline.publish(ch, a.video, dry_run=not a.real, privacy=a.privacy,
                                          publish_at=a.publish_at), ensure_ascii=False, indent=1))
    elif a.cmd == "run":
        pipeline.research(ch)
        opp = pipeline.select(ch)
        if not opp:
            print("nothing worth making today (no opportunity above threshold)")
            return
        run = pipeline.make(ch, opp)
        pub = ch.get("publish")
        if pub.get("enabled") and settings().get("publish", {}).get("enabled"):
            print(pipeline.publish(ch, run.id, dry_run=False))
        else:
            print(pipeline.publish(ch, run.id, dry_run=True))
        tk = pipeline.maybe_tiktok_draft(ch, run.id)
        if tk:
            print("tiktok:", json.dumps(tk, ensure_ascii=False, default=str))
    elif a.cmd == "stats":
        from .analytics.collect import collect, compare
        from .analytics.reporting import sync
        print("analytics rows:", collect(ch))
        print("reach:", json.dumps(sync(ch), ensure_ascii=False))
        print(json.dumps(compare(ch.slug), ensure_ascii=False, indent=1))
    elif a.cmd == "voice-prep":
        from .production.voice_prep import prepare
        ref = Path(ch.voice_cfg()["reference_wav"])
        r = prepare([Path(f) for f in a.files], ref.parent)
        print(json.dumps(r, ensure_ascii=False, indent=1))
    elif a.cmd in ("localize", "derive-shorts"):
        llm = {"provider": "file", "path": a.llm_file} if a.llm_file else None
        src = load_channel(a.src)
        if a.cmd == "localize":
            run = pipeline.localize(src, a.video, ch, llm)
            print("video:", run.dir / "final.mp4")
        else:
            for run in pipeline.derive_shorts(src, a.video, ch, a.n, llm):
                print("video:", run.dir / "final.mp4")
    elif a.cmd == "guia":
        from . import guide
        if not a.files:
            sys.exit("uso: python -m yan guia -c SLUG CARPETA [--subir]")
        llm = {"provider": "file", "path": a.llm_file} if a.llm_file else None
        for f in a.files:
            res = guide.make_episode(ch, Path(f), llm, upload=a.subir)
            print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
    elif a.cmd == "secuelas":
        from .research import sequels
        for o in sequels.queue(ch, n=a.n, dry=a.dry):
            print(f"{o['views']:>6} vistas  {o['parent']}  ->  {o['topic']}")
    elif a.cmd == "teaser":
        from . import teaser
        llm = {"provider": "file", "path": a.llm_file} if a.llm_file else None
        with db.connect() as con:
            row = con.execute("SELECT * FROM opportunities WHERE id=? AND channel=?", (a.opportunity, ch.slug)).fetchone() \
                if a.opportunity else None
        f = pipeline.data_dir() / "runs" / ch.slug / f"{a.video}-L" / "opportunity.json"
        if not row and a.video and f.exists():     # resume a pair by its base id
            opp = json.loads(f.read_text(encoding="utf-8"))
        else:
            opp = dict(row) if row else pipeline.select(ch)
        if not opp:
            sys.exit("no opportunity: pass --opportunity ID or run research first")
        lrun, trun = teaser.make_pair(ch, opp, llm, video_base=a.video, force_from=a.force_from)
        print("long video (16:9):", lrun.dir / "final.mp4")
        print("teaser (9:16):    ", trun.dir / "final.mp4")
    elif a.cmd == "teaser-link":
        from . import teaser
        vid = a.video or (a.files[0] if a.files else None)
        if not vid:
            sys.exit("usage: python -m yan teaser-link -c SLUG TEASER_ID [--url URL]")
        print(json.dumps(teaser.fill_link(ch, vid, a.url), ensure_ascii=False))
    elif a.cmd == "repair":
        run = pipeline.repair(ch, a.video)
        print("nothing to repair (QA passed, or the failure needs a new script)" if run is None else
              f"repaired: {run.dir / 'final.mp4'}")
    elif a.cmd == "say":
        from .production.tts import normalize, pick_engine, synth_all
        vc = ch.voice_cfg()
        text = " ".join(a.files)
        spoken = normalize.spoken(text, ch.language, vc["_lexicon"])
        print("written:", text)
        print("spoken: ", spoken)
        eng, _ = pick_engine({**vc, "engines": [a.engine]} if a.engine else vc)
        out = pipeline.data_dir() / "say"
        c = synth_all(eng, [spoken], out, display=[text])[0]
        print(f"engine: {eng.name}   file: {c.path}")
        print(f"verification: {c.meta.get('asr', 'not available for this engine')}")
        if c.meta.get("score") is not None:
            print(f"heard:   {c.meta.get('heard')}\nmatch:   {c.meta['score']}  (takes: {c.meta.get('attempts')})")
        if c.meta.get("flagged"):
            print(f"FLAGGED: {c.meta.get('flag_reason') or 'QA mismatch'}")
    elif a.cmd == "compare-voices":
        from .production.voice_compare import run as vrun
        print(vrun(ch, a.files))
    elif a.cmd == "retention":
        from .analytics.retention import analyse
        print(json.dumps(analyse(pipeline.Run(ch, a.video).dir, Path(a.csv)), ensure_ascii=False, indent=1))
    else:
        ap.error(f"unknown command {a.cmd}")


if __name__ == "__main__":
    main()
