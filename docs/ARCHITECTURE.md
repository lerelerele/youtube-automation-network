# Arquitectura — YouTube Automation Network (YAN)

La descripción de una etapa anterior (OAuth distinto por cada carpeta, solo Shorts, voz Chatterbox
como motor principal) ya no coincide con este PC. Lo que sigue es el estado actual del código y de
`settings.toml` / `channels/*/channel.toml`. Para clonar la parte gratuita: [REPLICAR.md](REPLICAR.md).

```
  channels/<slug>/channel.toml   identidad, idioma, nicho, voz, estilo, fuentes, publicación
                 │
                 │  En producción, 6 slugs en español recargados en cada vídeo:
                 │  tech-es, ciencia-es, historia-es, naturaleza-es, motor-es, games-es
                 │  Todos apuntan al mismo channel_id de YouTube: el canal
                 │
  ┌──────────── research ─────────────────────────────────────────────────────────┐
  │ news · google_trends · youtube_api · competitors · evergreen · outliers       │
  │ · last30days (si el canal lo activa)                                          │
  └──────────────┬────────────────────────────────────────────────────────────────┘
                 ▼ Signals / opportunities (SQLite)
            scoring 0-100 (factores etiquetados; Analytics puede sumar o restar temas)
                 ▼
            YAN-fabrica  (tarea de Windows; python -m yan factory)
                 │  recarga settings.toml y channel.toml en cada vídeo
                 │  el código Python solo se carga al arrancar
                 │
                 ├─ script    Ollama (Shorts: qwen2.5:14b; largos: Qwen3.6-27B)
                 │            ganchos con nota mínima 45 y bonus de patrón
                 │            (secreto+utilidad, pregunta con dato); si no llega, se
                 │            reescriben y, si sigue bajo, se descarta el tema
                 │            títulos de Shorts: se priorizan pregunta, hecho insólito
                 │            o promesa visual (esta última solo con clip real)
                 │            cierre del Short: pregunta de opinión; CTA de serie
                 │            solo si hay continuación real; comentario fijado con la pregunta
                 │            PUERTA DE HECHOS: cada cifra hablada ↔ claim con URL
                 ├─ tts       voz v6 (Qwen3-TTS afinado; rollback v5) → comprobación Whisper
                 │            léxico (assets/lexicon/es.toml; líneas «dueño» protegidas)
                 │            puerta TTS: se rehace lo dudoso; si sigue mal → Revisar voz
                 ├─ captions  tiempos por frase y por palabra → ASS + SRT
                 ├─ visuals   fondos, planos IA (ComfyUI), fotos libres, ownart, portada
                 ├─ music     pad procedimental o librería con licencia
                 ├─ compose   FFmpeg, paneo, subtítulos, ducking, -14 LUFS
                 ├─ qa / seo  control de calidad; descripción con fuentes y pie de voz
                 │
                 ├─ formato   Short 30–58 s  ·  o largo evergreen 8–12 min + teaser
                 │            tope global: 4 largos/día; si no hay material, va a Short
                 │
                 ▼
            export  → listos/<canal>/     (Revisar voz/contenido si un control lo retiene)
                 ▼
            publish  dry-run por defecto; en este PC la subida está activa en privado
                     un solo OAuth compartido (settings.toml [publish] secrets_dir)
                     comprueba que el token es del canal
                     sha256 para no subir el mismo fichero dos veces
                     privacidad private: la API de YouTube no deja público hasta la auditoría
                     TikTok: solo borrador, gancho de fábrica apagado
                 ▼
            YAN-analytics (diario 07:15) → métricas → peso en temas y ganchos
            YAN-vigilante (cada 10 min)  → avisos locales y reinicio controlado
```

## Cuentas y canales

1. **Un motor, N carpetas, una cuenta de YouTube en producción.** Cada nicho vive en
   `channels/<slug>/`. Los seis canales en español de la fábrica (`tech-es`, `ciencia-es`,
   `historia-es`, `naturaleza-es`, `motor-es`, `games-es`) tienen el mismo `publish.channel_id`
   y suben a `el canal`. El login OAuth es **uno y compartido**:
   `[publish] secrets_dir` en `settings.toml` apunta a una carpeta ignorada por git con
   `client_secret.json` y `token.json`. `python -m yan youtube-login` basta una vez.
   Si `secrets_dir` está vacío, el código sigue admitiendo OAuth por carpeta
   (`channels/<slug>/secrets/`), que es el diseño antiguo.

2. **Plantillas que no publican.** `tech-en`, `tech-de`, `tech-it`, `tech-pt` y `tech-zh`
   existen como canales en otros idiomas (`publish.enabled = false`, sin `channel_id`).
   `tech-es-largo` quedó como plantilla; en producción los largos salen de cada carpeta
   de nicho con la sección `[teaser]`, no de ese slug.

3. **Subida prudente.** El interruptor global `[publish] enabled` y el de cada canal deben
   estar en true. `allow_public = false` y `default_privacy = "private"`: un vídeo público
   u oculto pide autorización expresa, y además YouTube mantiene en privado lo que entra
   por la API hasta aprobar la auditoría de cumplimiento. Las claves, tokens y correos no
   se escriben en ficheros de configuración ni en el chat; se fijan con `setx`.

## Voz, ganchos, títulos y cierres

- **Voz de producción:** `owner_voice` (ajuste v6 de Qwen3-TTS, checkpoint-epoch-0).
  `require_owner_voice = true`: no se publica con una voz de respaldo. Chatterbox, Kokoro
  y eSpeak siguen en la cadena por si hace falta comparar o recuperar. ElevenLabs es
  opcional y de pago; en las descripciones se cita la voz «Álvaro Sereno» como pie, no
  como motor de producción.
- **Léxico:** `assets/lexicon/<idioma>.toml` y `[voice.lexicon]` del canal. El
  autoaprendizaje (`yan/production/tts/lexicon_learn.py`) no sobrescribe las líneas cuyo
  comentario lleva «dueño».
- **Puerta TTS** (`yan/production/tts_gate.py`, `[tts_gate]`): rehace líneas graves; si
  siguen dudosas, el vídeo se renderiza, va a `listos/<canal>/Revisar voz`, queda en
  `videos.hold` y no se sube. Una transcripción distinta de un nombre extranjero que suena
  igual no retiene el vídeo.
- **Revisión editorial** (`[variety]`): la similitud con guiones recientes, la falta de una
  perspectiva propia o una concentración alta de una plantilla visual envían el vídeo a
  `Revisar contenido`; se puede revisar, reescribir y volver a procesar. Es un filtro contra
  repetición, no una garantía de monetización de YouTube.
- **Ganchos** (`[hooks]`): nota mínima 45 (sin puntos de Analytics). Hasta 3 reescrituras.
  Los patrones «secreto + utilidad» y «pregunta con cifra o precio» ganan puntos de orden;
  no bajan el mínimo.
- **Títulos de Shorts** (`[titles]`): se priorizan la pregunta de curiosidad, el hecho
  insólito y la promesa visual. Un «Así es como…» / «Observa…» solo gana si hay un clip de
  vídeo real (no foto ni plano de IA). Los largos y los títulos ya publicados no se tocan.
- **Ganchos**: nota mínima `[hooks] min_score` (45) con hasta 3 reescrituras solo del gancho; además, una apertura (dos primeras palabras) usada 2 o más veces en los 10 últimos guiones del canal se reescribe con otra forma (`rotate_openings`, `opening_window`, `opening_max_repeats`). La repetición sola nunca descarta el vídeo.
- **Miniaturas**: cada vídeo nuevo obtiene una portada relacionada con el guion: horizontal 16:9 para largos y vertical 9:16 para Shorts, con el estilo de las referencias del dueño (imagen a sangre muy contrastada, titular condensado en mayúsculas, línea blanca + línea clave amarilla con contorno negro grueso, píldora roja del canal; en Shorts el titular va arriba, fuera de la zona que tapa la interfaz). Ajustables por canal en `[style]`: `thumb_font`, `thumb_highlight`, `thumb_badge_color`. El guion puede traer `thumbnail_sub` (píldora roja) y `thumbnail_tag` (etiqueta de una lista cerrada, validada contra las fuentes). En los Shorts nuevos, la imagen de la miniatura es también el fondo del primer plano (`first_frame_from_thumbnail`). El informe de Analytics agrupa por forma del gancho, estilo y extras de miniatura y plano inicial. ComfyUI genera una imagen propia cuando está disponible; si no, se usa un fotograma relacionado y, a falta de este, el fondo gráfico del canal. Se exportan junto al vídeo y YouTube recibe la portada del Short después de terminar su procesamiento. Los vídeos ya hechos conservan sus archivos.
- **Cierres de Shorts** (`[closing]`): última frase = pregunta de opinión; se acabó repetir
  el titular o decir «la fuente está en la descripción». El CTA de serie («suscríbete para
  el siguiente») solo aparece si hay una fecha próxima en el guion o al menos N vídeos
  recientes del canal sobre el mismo tema. El comentario fijado lleva la pregunta encima
  de las fuentes (`scripts/comment_sources.py`). Los largos conservan su cierre
  (`[outro_long]`).

## Fábrica, vigilante y analytics

- **YAN-fabrica** (`scripts/windows/register_factory.ps1`, `producir.ps1`): arranca al
  iniciar sesión. `python -m yan stop` escribe `data/STOP` y deja terminar el vídeo en
  curso. Los reinicios manuales piden aprobación; el vigilante tiene autorización permanente
  para el reinicio controlado.
- **YAN-vigilante** (`yan/watchdog.py`, cada 10 min): avisos locales si no termina ningún
  vídeo en 2 h (4 h si hay un largo en marcha), si el trabajador no está vivo o si hay un
  bucle de errores. Reinicia (el mismo `yan stop` + `Start-ScheduledTask YAN-fabrica`) cuando
  el código es más nuevo que el arranque del trabajador (espera 15 min sin ediciones), si la
  fábrica está muerta o si el registro lleva 90 min quieto. Como mucho 1 reinicio por hora;
  tras 3 fallidos seguidos deja de reiniciar y avisa. `data/WATCHDOG_PAUSE` lo pausa.
- **YAN-analytics** (`yan/analytics/daily.py`, 07:15): sync de solo lectura y aprendizaje
  de temas/ganchos (`[analytics]`).
- **Largos evergreen:** `[teaser] long_topics = "evergreen"`, mínimo 8 min, objetivo 8–12 min
  (`long_target_max_seconds = 720`), 1 largo/día por carpeta y 4 en total. Las noticias van
  a Short. Sin material suficiente, no se rellena: se hace un Short.
- **TikTok** (`yan/publish/tiktok.py`): solo borrador en la bandeja. `[tiktok] enabled = false`
  en la fábrica. Claves solo en el entorno.

## Decisiones que se mantienen

1. **Reanudable.** Cada etapa escribe un artefacto en `data/runs/<canal>/<video_id>/` y su
   estado en `stages`. `--force-from ETAPA` rehace desde ahí.
2. **Subtítulos a partir de la síntesis y de Whisper.** Los tiempos de frase salen de la
   locución; el reconocimiento afina la palabra y verifica la pronunciación.
3. **FFmpeg puro.** Sin moviepy ni ImageMagick.
4. **Honestidad medible.** La puntuación expone qué es hipótesis; la puerta de hechos bloquea
   cifras sin fuente; el manifiesto registra el motor de voz; la descripción cita las fuentes.

## Estructura

```
yan/
  config.py db.py pipeline.py cli.py factory.py watchdog.py teaser.py
  research/   collectors, news, evergreen, outliers, scoring
  content/    llm, hooks, script, titles, closing, longform, quality
  production/ tts/ (owner v6, chatterbox, lexicon_learn, normalize), tts_gate,
              subtitles, visuals, genclips, freeimages, ownart, music, compose, qa
  publish/    youtube.py   (OAuth compartido o por canal; privado por la auditoría)
              tiktok.py    (solo borrador)
  analytics/  daily.py, sync, learner, feedback, report
channels/<slug>/channel.toml
assets/lexicon/es.toml
scripts/windows/  setup.ps1 setup_tts_gpu.ps1 setup_qwen_tts.ps1
                  register_factory.ps1 register_watchdog.ps1
scripts/replicar.ps1   + docs/REPLICAR.md
data/  yan.sqlite3, runs/, logs/, listos/ (export), alerts/, STOP, WATCHDOG_PAUSE
```

## Añadir un canal

1. Copia una carpeta ya afinada (p. ej. `channels/tech-es`) a `channels/<nuevo>` y edita
   `channel.toml` (idioma, nicho, estilo, colores, fuentes, peso en `[factory]`).
2. La referencia de voz es común: `voices/owner/reference.wav` (docs/VOICE.md).
3. Si el nicho también sube a `el canal`, deja el mismo `publish.channel_id` y el
   `secrets_dir` global; no hace falta otro OAuth. Si es **otra** cuenta de YouTube:
   `channel_id` nuevo, `secrets_dir` vacío (carpeta `channels/<nuevo>/secrets/`) o una
   carpeta de secretos distinta, y `python -m yan youtube-login -c <nuevo>`.
4. `python -m yan doctor` y, si debe entrar en la fábrica, añade el slug a la tarea
   `YAN-fabrica` (`scripts\windows\register_factory.ps1 -Canales "..."`).
