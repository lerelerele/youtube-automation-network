# YouTube Automation Network (YAN)

*English · [Español](README.es.md)*

A YouTube Shorts and long-form video factory that runs on your own PC. It finds news and evergreen topics in the sources **you** choose, writes a fact-checked script, adds the voice-over, edits the video with captions, thumbnail and music, checks it and uploads it to your channel (as private).

You decide each channel's topic and where its facts come from: any RSS feed, Wikipedia, Google Trends or videos that are outperforming in your niche.

> **The default voice is "Álvaro Sereno" on ElevenLabs**, a warm, deep Castilian Spanish voice already used by hundreds of creators. You need an ElevenLabs account; if you don't have one yet, **[sign up through this link](https://try.elevenlabs.io/youtube-automation-network)**. It supports this project at no extra cost to you. Prefer your own voice? See [Use your own voice](#use-your-own-voice).

The bundled channel templates and prompts are tuned for **Spanish-language** channels (with templates in English, German, Italian, Portuguese and Chinese). Any language works by changing the channel's `language`, sources and voice.

## See it in action

These YouTube channels are run by this factory, unedited (Spanish):

| Channel | Topic |
|---|---|
| [@Notix24ES](https://www.youtube.com/@Notix24ES) | Video games |
| [@Tecnologíaen50segundos](https://www.youtube.com/@Tecnolog%C3%ADaen50segundos) | Technology and AI |
| [@Cienciaen50segundos](https://www.youtube.com/@Cienciaen50segundos) | Science |
| [@Historiaen50segundos](https://www.youtube.com/@Historiaen50segundos) | History |
| [@Naturalezaen50segundos](https://www.youtube.com/@Naturalezaen50segundos) | Nature |
| [@Motoren50segundos](https://www.youtube.com/@Motoren50segundos) | Cars |
| [@TheRealDDM](https://www.youtube.com/@TheRealDDM) | Music news (the author's music channel) |

## What it does

1. **Research** (`yan/research/`): recent news from your RSS feeds, evergreen topics from Wikipedia, trends, and outlier videos from small channels in your niche. Every topic is scored; off-niche topics are dropped.
2. **Write** (`yan/content/`): hook, facts with their source, title, description and thumbnail text. Local LLM (Ollama) by default.
3. **Voice** (`yan/production/tts/`): ElevenLabs, your own trained voice, or open voices (Kokoro, Chatterbox). Every line is checked with Whisper and redone if it is not intelligible.
4. **Edit** (`yan/production/`): stock footage, images and clips generated with ComfyUI (optional), animated captions, music and sound effects.
5. **Check and upload** (`yan/publish/`): quality gate, private upload to YouTube with pacing and no duplicates, captions and thumbnail.
6. **Learn** (`yan/analytics/`): reads your videos' views and repeats what works (follow-ups of the videos that outperform).

## Requirements

- Windows 10/11 (Linux works with minor tweaks), Python 3.12, `ffmpeg` on the PATH.
- [Ollama](https://ollama.com) with a ~14B model (e.g. `qwen2.5:14b`).
- For the default voice: an [ElevenLabs](https://try.elevenlabs.io/youtube-automation-network) account and API key.
- Optional: an NVIDIA GPU with 16 GB+ for generated clips (ComfyUI) and for your own trained voice.

## Install

```powershell
git clone https://github.com/lerelerele/youtube-automation-network
cd youtube-automation-network
powershell -ExecutionPolicy Bypass -File scripts\windows\setup.ps1
copy settings.example.toml settings.toml
setx ELEVENLABS_API_KEY "your_key"        # never write it in a file
```

## Your channel in 5 steps

Each folder in `channels/` is one YouTube channel. Ready-made templates with their sources: `tech-es`, `games-es`, `ciencia-es` (science), `historia-es` (history), `naturaleza-es` (nature), `motor-es` (cars), `musica-es` (music), plus `tech-en`, `tech-de`, `tech-it`, `tech-pt`, `tech-zh`.

1. Copy the closest template: `channels\tech-en` → `channels\my-channel`.
2. In `channels\my-channel\channel.toml`, set the topic and **your sources**:
   ```toml
   [channel]
   name = "My channel"
   language = "en"
   niche = "what the channel is about"
   [research]
   keywords = ["words", "a", "topic", "must", "contain"]   # niche filter
   exclude_keywords = ["things", "you", "do", "not", "want"]
   [research.news]
   feeds = ["https://a-site.com/feed", "https://another-site.com/rss"]   # any RSS or Atom feed
   [research.evergreen]
   queries = ["Wikipedia topics", "that never expire"]
   ```
3. Create the channel on YouTube and an OAuth "Desktop app" client in Google Cloud (YouTube Data API v3). Save its `client_secret.json` in `secrets\youtube\`.
4. Log in once: `.venv\Scripts\python -m yan youtube-login -c my-channel`. The channel ID is saved automatically.
5. Start: `.venv\Scripts\python -m yan factory -c my-channel` (or `producir.ps1`). Finished videos land in `listos\my-channel\` and are uploaded as private; you choose when to publish them.

Useful commands: `python -m yan research -c my-channel` (research only), `python -m yan make -c my-channel` (one video), `python -m yan stop` (stop after the current video).

## Use your own voice

Three options, from quickest to most work:

1. **Another ElevenLabs voice**: set `elevenlabs_voice_id` in `[voice]` to any voice in your account or in the Voice Library.
2. **Your voice cloned on ElevenLabs** (Instant or Professional Voice Clone): put its ID in `elevenlabs_voice_id` and remove `elevenlabs_library_owner`.
3. **Your voice trained on your PC, for free** (`training/voice/`): with a few hours of clean recordings and a 16 GB GPU you fine-tune a Qwen3-TTS model on your voice. Steps in `training/voice/README.md` (in Spanish). Then set `engines = ["owner_voice", ...]` and `require_owner_voice = true`.

The factory states in the description that the narration is synthetic and ticks YouTube's altered-or-synthetic-content box.

## Third-party licenses

- `vendor/youtube_agent_skill/`: MIT, © Jake Schincariol.
- `assets/fonts/`: Poppins and Noto Sans CJK, SIL Open Font License 1.1.
- `assets/emoji/`: Noto Emoji, Google (Apache-2.0).
- `assets/sfx/kenney/`: Kenney Interface Sounds (CC0).
- Models downloaded separately: Chatterbox (MIT), Qwen3-TTS (Apache-2.0), Whisper (MIT), Kokoro (Apache-2.0), FLUX.1 schnell and Wan 2.2 (Apache-2.0). Check each license before monetizing.

## License

[GNU AGPL-3.0](LICENSE). You can use it, modify it and monetize the videos it makes. If you offer a modified version as a service to others, you must publish your source code.
