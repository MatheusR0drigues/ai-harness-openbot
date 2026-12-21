# Arquitetura em 2 Camadas, Adapters Multi-Superfície e DAG Vertex AI

Referência técnica complementar de `product-video-tutorial` cobrindo a separação entre motor universal (Camada 1) e perfil/adapters do projeto consumidor (Camada 2), o contrato `.video-harness/`, a captura modular via `page.screencast`, o pipeline de áudio (`edge-tts` vs. Vertex AI Dual-Client ADC) e os 12 anti-padrões críticos.

## 1. Arquitetura em 2 Camadas e Contrato `.video-harness/`

Para evitar scripts frágeis acoplados a marca ou produto, a solução separa **Camada 1 (Motor Universal Determinístico)** da **Camada 2 (Adapters de Superfície + Perfil Declarativo por Projeto)**:

```text
Camada 1 — Motor Universal (agnóstico de projeto):
  validate -> probe -> audio-dag -> capture -> post -> qa
  - Schema Scene DSL + alinhamento SequenceMatcher (at_word)
  - Compilador W3C DTCG 2025.10 -> CSS vars + tokens M3E, BGR .ass (&H00BBGGRR) e hex FFmpeg
  - Áudio: edge-tts WordBoundary (draft) | Vertex AI Dual-Client ADC (studio)
  - Captura: Playwright >= 1.66 (page.screencast, Top Layer LIFO, Fitts, in-page type) + HTML/CSS/SVG nativo (fallback PNG)
  - Módulos programáticos opcionais: segmentos CFR isolados via FFmpeg ou OpenTimelineIO (.otio)
  - Pós & QA: FFmpeg 2:3 libass dock, PCM + Ducking Log-Domain, QA 2 estágios (incl. Teste Mudo)

Camada 2 — Perfil Declarativo no Repositório Consumidor (.video-harness/):
  .video-harness/
    brand.tokens.json        # Design Tokens W3C DTCG 2025.10 (contraste WCAG >= 4,5:1 na doca)
    brand.profile.yaml       # voice_id ou voz base, trilha cacheada, logo, geometria
    mocks/                   # Payloads 100% sintéticos aderentes a OpenAPI/DTOs (zero PII real)
    episodes/<ep>.yaml       # Cenas declarativas com at_word e traceability
```

### Contrato Mínimo de Episódio e Design Tokens W3C DTCG `2025.10`

- **Rastreabilidade (`traceability`):** cada cena declara `routes` (ex.: `["/#/catalog"]`), `source_globs` (ex.: `["web/src/features/**"]`) e `openapi_ops` opcionais para detecção de *drift* quando o código-fonte evoluir.
- **Tokens DTCG (`$schema: https://www.designtokens.org/schemas/2025.10/format.json`):** derivam em um único ponto as variáveis CSS de motion graphics HTML/CSS/SVG, overlays e slates (incluindo molas M3E), a paleta `[V4+ Styles]` do `.ass` em ordem **BGR** (`&H00BBGGRR`) e as cores `0xRRGGBB` dos filtros `pad`/`color` do FFmpeg. A doca de legenda e os cartões devem manter contraste `>= 4,5:1` (WCAG AA) entre fundo e texto.
- **Higiene de Segurança e Segredos:** `mocks/` usa exclusivamente dados sintéticos (zero PII real); cabeçalhos/tokens fictícios são montados em tempo de execução (`["demo", "csrf", "local"].join("-")`) para nunca acionar scanners de segredos; qualquer conteúdo extraído do DOM ou de logs é tratado como dado não confiável (`OWASP LLM01/LLM02`); o código-fonte da aplicação gravada permanece intocado.

## 2. Matriz de Adapters Multi-Superfície (Camada 2)

| Superfície | Sinal de Boot / Prontidão | Barreira `waitSettled()` | Isolamento de Chrome e Dados Sintéticos | Seed Rápido por Cena |
| :--- | :--- | :--- | :--- | :--- |
| **React / Web SPA** | `domcontentloaded` + `document.fonts.ready` + `img.decode()` | Animações finitas concluídas + `2` ciclos `rAF` com `DOMRect` estável (`< 0,5 px`) | Mocks 100% sintéticos via `page.route('**/api/v1/**')` (**nunca** `**/api/**`, que intercepta `/src/api/*.ts` no Vite) + interceptação HTTPS mock para Signed URLs | Rota direta (`/#/<rota>`) + estado/fixture JSON por cena |
| **Streamlit** | `[data-testid="stApp"][data-test-connection-state="CONNECTED"]` (proibido `networkidle`) | `0` `stStatusWidget`, `0` `stSkeleton`, `0` `stSpinner` + `2` ciclos `rAF` estáveis | `STREAMLIT_CLIENT_TOOLBAR_MODE=viewer` + CSS `visibility: hidden; height: 0;` em `stDecoration`/`stToolbar` | Query params + seeds determinísticas **fora** de `@st.fragment`; desativar `run_every` |
| **Power BI** | `report.on('rendered')` via `powerbi-client` (fallback iframe + spinners) | Contagem de `report.on('visualRendered')` concluídos após queries DAX + `2` `rAF` | `panes.filters.visible: false`, `pageNavigation.visible: false`, Embed Token com RLS sintética ou máscara no overlay | `report.setPage()`, `bookmarksManager.apply()` e filtros JS SDK antes de `screencast.start()` |

## 3. Áudio Estágio 1 (`--mode draft` com `edge-tts`, US$ 0,00)

Antes de qualquer chamada paga em nuvem, valide roteiro, pausas, âncoras `at_word` e trajetória Fitts com `edge-tts` (`>= 7.4`) usando `boundary="WordBoundary"` (`offset / 10_000_000.0` converte ticks de 100 ns para segundos):

```python
from pathlib import Path
import edge_tts


async def synth_draft_word_boundary(
    text: str, out_mp3: Path, voice: str = "pt-BR-FranciscaNeural", rate: str = "-4%"
) -> list[dict[str, float | str]]:
    comm = edge_tts.Communicate(text, voice=voice, rate=rate, boundary="WordBoundary")
    audio_chunks: list[bytes] = []
    words: list[dict[str, float | str]] = []
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            audio_chunks.append(chunk["data"])
        elif chunk["type"] == "WordBoundary":
            start = chunk["offset"] / 10_000_000.0
            dur = chunk["duration"] / 10_000_000.0
            words.append({"text": chunk["text"], "startSec": start, "endSec": start + dur})
    out_mp3.write_bytes(b"".join(audio_chunks))
    return words
```

| Dimensão | `--mode draft` (Rascunho Gratuito) | `--mode studio` (Master Vertex AI) |
| :--- | :--- | :--- |
| **Narração & Timestamps** | `edge-tts` (`WordBoundary`, `-4%`) — `US$ 0,00` | `gemini-3.8-flash-tts` / `lite-tts` + `gemini-transcribe-1@us` (`WER`) |
| **Browser & `screencast`** | Viewport DOM `1920x1080` -> `1280x720 @ 24 fps` | Viewport DOM `1920x1080` -> `1920x1080 @ 30 fps` |
| **FFmpeg & Áudio** | `720p`, `-preset ultrafast -crf 24`, mix 1-pass `AAC 128k` | `1080p`, `-preset veryfast -crf 18 -tune animation`, `loudnorm` 2-pass + `alimiter 4x` `AAC 256k` |

## 4. DAG Vertex AI Dual-Client ADC (`--mode studio`)

- **Autenticação obrigatória:** `google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])` seguido de `creds.with_quota_project(GCP_PROJECT_ID)` (lido de variável de ambiente; **zero `API_KEY` hardcoded**).
- **Arquitetura Dual-Client:**
  - `global_client` (`location="global"`): `gemini-3.8-flash-tts` / `gemini-3.8-flash-lite-tts` (`response_modalities=["AUDIO"]`), Voice Remixing persistente (`voices.create(store=True, voice=...)` **sem** `"model"` no dict `voice`, que causa HTTP `400`, mantendo fallback transparente para `PrebuiltVoiceConfig` se retornar `FAILED_PRECONDITION`) e trilha instrumental reutilizável 1x por projeto via `lyria-3-pro-preview` com `interactions.create(store=False)` (e fallback `generate_content`).
  - `stt_client` (`location="us"` ou `"eu"`): obrigatório para `gemini-transcribe-1` (retorna HTTP `404` em `global`), configurado com `mode="VERBATIM"`, `word_timestamp=True`, `language_codes=["pt-BR"]` e `custom_vocabulary` (até 100 termos), com fallback `404 -> gemini-3.5-transcribe` em `global` (omitindo `custom_vocabulary` junto a `word_timestamp` no `3.5`), seguido de auditoria de pronúncia (`WER`).
- **Concorrência e Resiliência:** nunca coloque instruções de atuação dentro de `parts[].text`; nunca use Batch API para poucas cenas; execute *pipelining* `asyncio` com `Semaphore(4)` (TTS) / `Semaphore(5)` (STT), *stagger* inicial de `100 ms`, backoff exponencial com *full jitter* em HTTP `429/5xx` e cache `SHA-256(text + style + voice_id + model)`.

```python
import asyncio, hashlib, json, os, random
from pathlib import Path
import google.auth
from google import genai
from google.genai import errors as genai_errors, types


def build_vertex_clients(project_id: str, stt_location: str = "us"):
    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    scoped = creds.with_quota_project(project_id)
    global_client = genai.Client(
        vertexai=True, project=project_id, location="global", credentials=scoped
    )
    stt_client = genai.Client(
        vertexai=True, project=project_id, location=stt_location, credentials=scoped
    )
    return global_client, stt_client


async def with_retry(coro_fn, max_attempts: int = 5, base_delay: float = 1.5):
    for attempt in range(1, max_attempts + 1):
        try:
            return await coro_fn()
        except genai_errors.APIError as exc:
            if (
                getattr(exc, "code", None) not in (429, 500, 502, 503, 504)
                or attempt == max_attempts
            ):
                raise
            await asyncio.sleep(random.uniform(0, base_delay * (2 ** (attempt - 1))))


def create_or_fallback_voice(global_client, prompt_text: str, base_voice: str = "Zephyr") -> str:
    try:
        # Nao passar "model" dentro do dict voice quando store=True (evita HTTP 400).
        created = global_client.voices.create(
            store=True,
            voice={
                "type": "VOICE_TYPE_PROMPTED",
                "language_code": "pt-BR",
                "prompted": {"base_voice": base_voice, "input": prompt_text},
            },
        )
        return created.name
    except genai_errors.APIError as exc:
        if "FAILED_PRECONDITION" in str(exc) or getattr(exc, "code", None) == 400:
            return base_voice  # Fallback limpo para PrebuiltVoiceConfig
        raise
```

## 5. Captura Modular (`page.screencast`) e `waitBoxStable`

- **Flags determinísticas do Chromium:** `--font-render-hinting=none --disable-lcd-text --force-color-profile=srgb --force-device-scale-factor=1 --disable-partial-raster`.
- **Captura por cena (`Playwright >= 1.66`):** usar `page.screencast.start/stop` após preparar rota, mocks e `waitBoxStable` (animações finitas concluídas + `2` ciclos `rAF` com `|Δrect| < 0,5 px`). **Proibido** `HeadlessExperimental.beginFrame`. Se 2 encoders VP8 paralelos causarem contenção de CPU ou drift de timestamp, gravar cenas UI sequencialmente.
- **Vinhetas (*Slates*) e Cenas Explicativas Nativas:** priorizar `intro_slate`, `outro_slate`, cartões de entrega e cenas explicativas compilados como motion graphics nativos em **HTML/CSS/SVG** dentro do pipeline determinístico existente (zero nova dependência externa obrigatória). Manter `PNG` estático (`1920x972` no `studio` / `1280x648` no `draft`) explicitamente como **fallback de baixo custo** direto no FFmpeg (`0 s` de browser).

### 5.1 Módulos Programáticos Opcionais em Segmentos CFR Isolados

Quando o escopo exigir recursos além do núcleo nativo HTML/CSS/SVG, adotar motores externos apenas como extensões opcionais por projeto (sem alterar `external_requirements` obrigatórios da skill):

| Caso de Uso | Motor / Ferramenta Opcional | Critério de Adoção e Licença |
| :--- | :--- | :--- |
| **Diffs de código (equipe pequena)** | `Remotion` v4+ + `Code Hike v1` ou `@shikijs/magic-move` | Gratuito para equipes de até `3` pessoas |
| **Diffs de código / cenas programáticas (equipe maior)** | `HyperFrames` ou `Revideo` | Equipes de `>= 4` pessoas (`HyperFrames` Apache 2.0; `Revideo` MIT) |
| **Diagramas vivos e arquitetura** | `Mermaid` (`.mmd`) + `Markdy`, `Dashmotion` ou `Excalidraw CLI` | Fluxogramas, sequências e diagramas técnicos dinâmicos |
| **Fórmulas e matemática simbólica** | `Manim CE` | Exclusivamente para equações LaTeX e provas matemáticas |

- **Regra inegociável de isolamento CFR:** é **proibido** sobrepor cenas programáticas (`Remotion`, `Motion Canvas` ou equivalentes) diretamente sobre capturas de navegador em **VFR** (*Variable Frame Rate*). Renderizar cada cena programática como clipe **CFR isolado**, validar paridade via `ffprobe`, concatenar apenas vídeo via FFmpeg (`-an`, `-c:v copy` seguido de re-encode web obrigatório) ou compor a linha do tempo via ponte **OpenTimelineIO (`.otio`)**.

## 6. Os 12 Anti-Padrões Críticos (Evitar Sempre)

| Anti-Padrão | Falha / Sintoma | Substituição Determinística |
| :--- | :--- | :--- |
| 1. `HeadlessExperimental.beginFrame` | Removido no Chromium 147+, trava ou exige binário fixado | Usar `page.screencast.start/stop` por cena (`Playwright >= 1.66`) |
| 2. `gemini-transcribe-1` em `global` ou `lyria` sem fallback | HTTP `404` em `global` ou `400` no Vertex AI | `stt_client` em `us`/`eu` (fallback `3.5-transcribe` em `global` sem `custom_vocabulary`); `interactions.create(store=False)` para Lyria |
| 3. Concatenar clipes já com áudio AAC (`-c copy`) | `2.112` amostras (`~44 ms`) de *priming* criam cliques e deriva A/V | Concatenar apenas vídeo (`-an` -> `-c:v copy`) e masterizar áudio contínuo em WAV PCM 48 kHz |
| 4. Omitir `level=disabled` no `alimiter` | `auto_level=1` reamplifica o sinal e viola teto `-1,0 dBTP` | Fixar `level=disabled:latency=enabled` após `aresample=192000:resampler=soxr` |
| 5. Usar `-tune stillimage` em captura de UI | Parâmetros fotográficos aumentam tamanho e reduzem velocidade | Usar `-preset veryfast -crf 18 -tune animation -x264-params keyint=60:min-keyint=60:scenecut=0:deblock=-1,-1:aq-mode=2` |
| 6. Passar `1920x1080` pela `libass` ou caminho `C:\` em `ass=` | ~`10x` mais pixels em CPU e quebra do parser FFmpeg pelo `:` | Isolar `ass=` na doca inferior (`1920x108` ou `1280x72`) com `cwd` + caminhos POSIX relativos + `vstack` |
| 7. Expressões longas de `volume=` na CLI ou sem `asetnsamples` | Estoura limite de CLI no Windows e gera *zipper noise* | Usar `asetnsamples=n=256` e arquivo UTF-8 via `-/filter_complex` (fallback `-filter_complex_script` no FFmpeg `<= 7`) |
| 8. Direções de atuação em `parts[].text` ou `model` em `voices.create` | Modelo TTS lê direções literalmente; `voices.create` retorna `400` | Travar `voice_id` sem `"model"` (fallback `PrebuiltVoiceConfig`) e manter `parts[].text` só com fala |
| 9. Batch API para poucas cenas ou `**/api/**` no Vite | Fila Batch imprevisível; `**/api/**` intercepta `/src/api/*.ts` | Usar `asyncio` + `Semaphore(4)`/`(5)` com full jitter e `page.route('**/api/v1/**')` |
| 10. `MutationObserver` na Top Layer, `networkidle` no Streamlit ou `-shortest` | Flicker de 1–2 frames após `showModal()`, deadlock WebSocket, corte de áudio | Patch síncrono em `addInitScript`, `CONNECTED` + `0` spinners no Streamlit e `apad=whole_dur` + `atrim` |
| 11. Partir após a palavra (sem `lead_ms`) e `pressSequentially` longo | Mouse atrasa `1,5–3,5 s`; `3 x N` round-trips CDP atrasam `~2 s` | Usar `Arrival-Anchored at_word` (`t_depart = max(0, t_word - lead_ms)`, `|drift_ms| <= 450 ms`) e digitação *in-page* (`<= 12` passos) |
| 12. Spotlight `rAF` sem auto-dismiss, retenção pós-clique ou vazamento de `transition` | Contorno fica preso em troca de aba/modal ou desliza entre saltos `> 180 px` | Verificar `isConnected`/`checkVisibility()`/oclusão `<dialog open>` no `rAF`, dismiss no clique junto ao ripple e resetar `hl.style.transition = "opacity 150ms ease-out"` |
