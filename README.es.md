# YouTube Automation Network (YAN)

*[English](README.md) · Español*

Fábrica de Shorts y vídeos largos para YouTube que funciona en tu PC: busca noticias y temas que no caducan en las fuentes que tú elijas, escribe el guion con datos verificables, pone la voz, monta el vídeo con subtítulos, miniatura y música, lo revisa y lo sube a tu canal (en privado).

Tú decides el tema de cada canal y de dónde salen los datos: cualquier RSS, Wikipedia, Google Trends o vídeos que están funcionando en tu nicho.

> **La voz por defecto es «Álvaro Sereno» de ElevenLabs**, una voz castellana cálida y grave que ya usan cientos de creadores. Necesitas una cuenta de ElevenLabs; si aún no la tienes, **créala desde [este enlace](https://try.elevenlabs.io/youtube-automation-network)**: así apoyas este proyecto sin pagar nada de más. ¿Prefieres tu propia voz? Mira [Usar tu voz](#usar-tu-voz).

## Míralo funcionando

Estos canales de YouTube los hace esta fábrica, sin retoques:

| Canal | Tema |
|---|---|
| [@Notix24ES](https://www.youtube.com/@Notix24ES) | Videojuegos |
| [@Tecnologíaen50segundos](https://www.youtube.com/@Tecnolog%C3%ADaen50segundos) | Tecnología e IA |
| [@Cienciaen50segundos](https://www.youtube.com/@Cienciaen50segundos) | Ciencia |
| [@Historiaen50segundos](https://www.youtube.com/@Historiaen50segundos) | Historia |
| [@Naturalezaen50segundos](https://www.youtube.com/@Naturalezaen50segundos) | Naturaleza |
| [@Motoren50segundos](https://www.youtube.com/@Motoren50segundos) | Motor |
| [@TheRealDDM](https://www.youtube.com/@TheRealDDM) | Noticias de música (el canal musical del autor) |

## Qué hace

1. **Investiga** (`yan/research/`): noticias de tus RSS de los últimos días, temas evergreen de Wikipedia, tendencias y vídeos atípicos de canales pequeños de tu nicho. Puntúa cada tema y descarta lo que no es del nicho.
2. **Escribe** (`yan/content/`): guion con gancho, datos con su fuente, título, descripción y miniatura. Un LLM local (Ollama) por defecto.
3. **Pone la voz** (`yan/production/tts/`): ElevenLabs, tu voz entrenada o voces libres (Kokoro, Chatterbox). Cada frase se comprueba con Whisper; si no se entiende, se repite.
4. **Monta** (`yan/production/`): fondos de stock, imágenes y planos generados con ComfyUI (opcional), subtítulos animados, música y efectos.
5. **Revisa y sube** (`yan/publish/`): control de calidad, subida privada a YouTube con ritmo y sin duplicados, subtítulos y miniatura.
6. **Aprende** (`yan/analytics/`): lee las vistas de tus vídeos y repite lo que funciona (segundas partes de los que despuntan).

## Requisitos

- Windows 10/11 (también funciona en Linux con ajustes menores), Python 3.12, `ffmpeg` en el PATH.
- [Ollama](https://ollama.com) con un modelo de unos 14B (por ejemplo `qwen2.5:14b`).
- Para la voz por defecto: cuenta de [ElevenLabs](https://try.elevenlabs.io/youtube-automation-network) y su clave de API.
- Opcional: GPU NVIDIA de 16 GB o más para planos generados (ComfyUI) y para usar tu voz entrenada.

## Instalación

```powershell
git clone https://github.com/lerelerele/youtube-automation-network
cd youtube-automation-network
powershell -ExecutionPolicy Bypass -File scripts\windows\setup.ps1
copy settings.example.toml settings.toml
setx ELEVENLABS_API_KEY "tu_clave"        # nunca la escribas en un archivo
```

## Tu canal en 5 pasos

Cada carpeta de `channels/` es un canal de YouTube. Vienen plantillas listas con sus fuentes: `tech-es`, `games-es`, `ciencia-es`, `historia-es`, `naturaleza-es`, `motor-es`, `musica-es` y versiones en otros idiomas.

1. Copia la plantilla más parecida: `channels\tech-es` → `channels\mi-canal`.
2. En `channels\mi-canal\channel.toml` pon el tema y **tus fuentes**:
   ```toml
   [channel]
   name = "Mi canal"
   niche = "de qué va el canal"
   [research]
   keywords = ["palabras", "que", "debe", "tener", "un", "tema"]   # filtro del nicho
   exclude_keywords = ["lo", "que", "no", "quieres"]
   [research.news]
   feeds = ["https://una-web.com/feed", "https://otra-web.com/rss"]  # cualquier RSS o Atom
   [research.evergreen]
   queries = ["temas de Wikipedia", "que no caducan"]
   ```
3. Crea el canal en YouTube y una aplicación OAuth «de escritorio» en Google Cloud (API de YouTube Data v3). Guarda su `client_secret.json` en `secrets\youtube\`.
4. Inicia sesión una vez: `.venv\Scripts\python -m yan youtube-login -c mi-canal`. El ID del canal se guarda solo.
5. Arranca: `.venv\Scripts\python -m yan factory -c mi-canal` (o `producir.ps1`). Los vídeos terminados quedan en `listos\mi-canal\` y se suben en privado. Tú decides cuándo publicarlos.

Comandos útiles: `python -m yan research -c mi-canal` (solo investigar), `python -m yan make -c mi-canal` (un vídeo), `python -m yan stop` (parar al terminar el vídeo en curso).

## Usar tu voz

Tres opciones, de más rápida a más trabajo:

1. **Otra voz de ElevenLabs**: cambia `elevenlabs_voice_id` en `[voice]` por la de cualquier voz de tu cuenta o de la Voice Library.
2. **Tu voz clonada en ElevenLabs** (Instant o Professional Voice Clone): pon su ID en `elevenlabs_voice_id` y borra `elevenlabs_library_owner`.
3. **Tu voz entrenada en tu PC, gratis** (`training/voice/`): con unas horas de audio tuyo limpio y una GPU de 16 GB se ajusta un modelo Qwen3-TTS a tu voz. Pasos en `training/voice/README.md`. Después pon `engines = ["owner_voice", ...]` y `require_owner_voice = true`.

La fábrica indica en la descripción que la narración es sintética y marca la casilla de contenido alterado de YouTube.

## Licencias de terceros

- `vendor/youtube_agent_skill/`: MIT, © Jake Schincariol.
- `assets/fonts/`: Poppins y Noto Sans CJK, SIL Open Font License 1.1.
- `assets/emoji/`: Noto Emoji, Google (Apache-2.0).
- `assets/sfx/kenney/`: Kenney Interface Sounds (CC0).
- Modelos que se descargan aparte: Chatterbox (MIT), Qwen3-TTS (Apache-2.0), Whisper (MIT), Kokoro (Apache-2.0), FLUX.1 schnell y Wan 2.2 (Apache-2.0). Comprueba cada licencia antes de monetizar.

## Licencia

[GNU AGPL-3.0](LICENSE). Puedes usarla, modificarla y ganar dinero con los vídeos que haga. Si ofreces una versión modificada como servicio a otros, tienes que publicar tu código.
