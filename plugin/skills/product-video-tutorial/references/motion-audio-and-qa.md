# Movimento Fitts, Sincronia por Chegada, Áudio Broadcast e QA em 2 Estágios

Referência operacional de `product-video-tutorial` para física do cursor, orçamento cognitivo, alinhamento `at_word`, digitação *in-page*, guarda síncrona LIFO de Top Layer, auto-dismiss do spotlight, composição FFmpeg `2:3`, Ducking Log-Domain e QA em 2 estágios.

## 1. Orçamento Cognitivo, Alinhamento `SequenceMatcher` e `Arrival-Anchored at_word`

- **Orçamento Cognitivo por Cena (`<= 3–4` ações visuais):** nunca comprimir formulários ou drawers extensos em uma única cena; dividi-los em `2+` cenas dedicadas para manter leitura calma e tempo de absorção.
- **Granularidade `1:1` de Âncoras:** cada alvo visual ou campo tem sua própria âncora (`word` ou `phrase` + `occurrence` 1-based), espaçadas por `>= 1,6 s` no roteiro. Alinhar as palavras do roteiro aos timestamps acústicos (`edge-tts` no `draft`; `gemini-transcribe-1` no `studio`) via `difflib.SequenceMatcher`. Se a âncora não existir ou falhar na resolução, lançar **`ValueError` imediato** (proibido fallback silencioso como `0.4 * dur`).
- **Sincronia por Chegada (`Arrival-Anchored at_word`):** nunca iniciar o movimento quando a palavra já foi dita. Calcular `lead_ms = hide_ms + move_ms + dwell_ms` previamente, iniciar o deslocamento em `t_depart = max(0, t_word - lead_ms)` e alinhar o pouso/clique exato com `syncWait(page, t0, t_word)`.
- **Gates de Sincronia e Cauda Elástica na Captura:**
  - Exigir `|drift_ms| <= 450 ms` em `100%` dos beats capturados.
  - Exigir `silentSpillSec = lastActionSec - (padBeforeSec + audioDurationSec) <= 0,90 s` (nenhuma ação visual continua no mudo após a narração).
  - Aplicar cauda elástica no fechamento da cena: `finalStopSec = max(sceneBudgetSec, lastActionSec + 0,95)`.

## 2. Física M3E, Fitts, Digitação *In-Page*, Top Layer LIFO e Zero Resíduo de Spotlight

### Núcleo Partilhado de Física M3E e Tokens DTCG `2025.10`

- **Molas Espaciais (*Spatial Springs*):** aplicadas a posição, escala e forma em dois perfis — *Standard* (`ζ = 0,9`, *overshoot* de `0,15%` para clareza técnica) e *Expressive* (`ζ = 0,6–0,8`, *overshoot* de `1,52%–9,48%` para destaques táteis).
- **Molas de Efeitos (*Effects Springs*):** amortecimento crítico obrigatório (`ζ = 1,0`, `0%` de *overshoot*) em opacidade, cor e elevação para eliminar *shimmer* e oscilação visual.
- **Consciência de Origem e Fallbacks CSS:** manter `transform-origin` ancorado ao elemento gatilho, proibir curvas `linear` para movimento de interface e derivar todas as variáveis CSS, estilos `.ass` (`&H00BBGGRR`) e cores FFmpeg de `brand.tokens.json` (W3C DTCG `2025.10`, contraste `>= 4,5:1` WCAG AA).
- **Sincronia de Pico de SFX:** alinhar o pico de efeito sonoro (SFX) ao instante de velocidade máxima da mola (`28–60 ms` no perfil *Standard* e `41–76 ms` no perfil *Expressive*).

| Categoria | Uso | Curva CSS (`cubic-bezier`) | Duração Alvo |
| :--- | :--- | :--- | :--- |
| **Spatial · Enter** | Entrada de badges, cards e ripples | `cubic-bezier(0.16, 1, 0.3, 1)` | `240–360 ms` |
| **Spatial · Move (Cursor)** | Lei de Fitts guiada pelo olhar | `cubic-bezier(0.25, 0.1, 0.25, 1.0)` | `clamp(480, 380 + 0,42 * dist_px, 920) ms` |
| **Spatial · Move (Spotlight)** | Deslizamento curto (`<= 180 px`) | `cubic-bezier(0.2, 0, 0, 1)` | `320–420 ms` |
| **Spatial · Exit** | Saída de cards e overlays | `cubic-bezier(0.7, 0, 0.84, 0)` | `160–220 ms` |
| **Effects** | Opacidade, cor e elevação | `ease-out` (amortecimento crítico) | `100–220 ms` |

- **Cursor Fitts:** inicializado visível em `(960, 520)`, com *dwell* pré-clique de `210 ms` (`190–230 ms`) antes do *ripple* e `locator.click()`.
- **Digitação *In-Page* sem Jitter IPC (`1` chamada):** substituir `pressSequentially` caractere a caractere (`3 x N` round-trips CDP, atraso de `~2 s` em textos de `30+` chars) por progressão em `<= 12` passos dentro de um único `locator.evaluate` usando `nativeInputValueSetter` + `new InputEvent("input", { bubbles: true })`, seguida de asserção `inputValue() === text`.
- **Guarda Síncrona LIFO de Top Layer (`context.addInitScript`):** fazer *monkey-patch* síncrono de `HTMLDialogElement.prototype.showModal` e `HTMLElement.prototype.showPopover` re-empilhando o overlay (`ov.hidePopover(); ov.showPopover()`) na **mesma task JS** antes do *Layout/Paint*, eliminando *flicker* de 1–2 frames atrás de `::backdrop`:

```js
const TOP_LAYER_GUARD_SCRIPT = () => {
  const OVERLAY_ID = "vh-tut-layer";
  const ensureOverlayOnTop = () => {
    const ov = document.getElementById(OVERLAY_ID);
    if (ov && ov.matches(":popover-open")) {
      ov.hidePopover();
      ov.showPopover();
    }
  };
  const origShowModal = HTMLDialogElement.prototype.showModal;
  HTMLDialogElement.prototype.showModal = function (...args) {
    const ret = origShowModal.apply(this, args);
    ensureOverlayOnTop();
    return ret;
  };
  const origShowPopover = HTMLElement.prototype.showPopover;
  HTMLElement.prototype.showPopover = function (...args) {
    const ret = origShowPopover.apply(this, args);
    if (this.id !== OVERLAY_ID) ensureOverlayOnTop();
    return ret;
  };
};
```

- **Auto-Dismiss Reativo do Spotlight (`rAF` + Clique Imediato):**
  - Deslizar o contorno (`.hl-slide`) apenas quando a distância até o próximo alvo for `<= 180 px`. Acima de `180 px`, ocultar (`150 ms`), **resetar explicitamente `hl.style.transition = "opacity 150ms ease-out"`** (impedindo vazamento de transição espacial inline no próximo salto) e revelar após `waitBoxStable`. Em elementos fragmentados (grades/calendários), usar máscara SVG multi-retângulo (`spotlight_multi_rect`).
  - No `tick` do `requestAnimationFrame`, ocultar imediatamente (`opacity 100ms`) se `!el.isConnected`, `!el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })`, `dialog:not([open])`, `rect.width <= 0 || rect.height <= 0` ou oclusão por outro `<dialog open>` (`!dialog.contains(el)`).
  - Em **cliques**, enquadrar o alvo `~350 ms` antes e disparar o dismiss imediato (`100 ms`) simultaneamente ao *ripple* logo antes de `locator.click()` (garantindo **zero resíduo** pós-clique em troca de aba, painel ou fechamento de modal); em **digitação**, expirar por token `~140 ms` após o último caractere; em **focos transitórios**, suportar `holdMs` explícito.

### 2.1 Motion Graphics Nativos em HTML/CSS/SVG

- **Slates e Cartões Determinísticos:** compilar `intro_slate`, `outro_slate`, cartões de entrega e cenas explicativas em **HTML/CSS/SVG** nativo usando tokens W3C DTCG `2025.10` (`>= 4,5:1`), mantendo `PNG` estático (`1920x972` / `1280x648`) como fallback de baixo custo.
- **Stagger e Bento Grids:** aplicar *stagger* de `4–6` frames (`60–100 ms`) entre título e benefício; estruturar resumos multi-métrica como **Bento Grids** com `4–12` cartões e estritamente `1` conceito por cartão.
- **Simplified UI (SUI):** reconstruir o componente essencial em tipografia ampliada e limpa, sem ruído de chrome, para demonstrar claramente o arco `gatilho -> feedback -> resultado`.
- **Revelação Progressiva de Gráficos:** animar na ordem estrita `eixos/linha de base -> marcas de dados -> rótulos diretos`, limitando a paleta a `<= 6` cores categóricas e exibindo título interpretativo.
- **Diagramas e Fluxos Animados (`at_word`):** usar SVG com `stroke-dashoffset` e `clip-path`, badges/callouts cinéticos, contadores numéricos e comparações antes/depois ancorados em `at_word`, respeitando o orçamento cognitivo de `<= 3–4` ações visuais por cena.
- **Nitidez de Ícones e Vetores Anti-Aliasing (Zero Serrilhado):** renderizar ícones exclusivamente como SVG vetorial limpo em `viewBox` inteiro (`24x24`/`32x32`) com `shape-rendering="geometricPrecision"`, `vector-effect="non-scaling-stroke"`, `stroke-linecap="round"`, `stroke-linejoin="round"` e traço mínimo `>= 2 px` (traços finos `< 1,8 px` serrilham sob subamostragem de croma `yuv420p`); nunca escalar caches raster `1x` de `transform: scale()` acima da resolução nativa (preferir `transform: none` após estabilizar) e, em cenas dedicadas de motion graphics HTML/CSS/SVG, capturar com **supersampling `2x`** (`device_scale_factor=2` seguido de `scale=...:flags=lanczos` no FFmpeg) para anti-aliasing subpixel real.

## 3. Modo B — Estrutura "Carimbo" para Patch Notes (`25–45 s`)

| Beat | Cena | Duração | Direção |
| :--- | :--- | :--- | :--- |
| 1 | **The Stamp** | `~4 s` | Logomarca + nome do produto + versão/data ISO 8601 |
| 2 | **Entrega 1** | `~5 s` | Título (`<= 6` palavras) + benefício direto e pré-requisito ao lado |
| 3 | **Entrega 2** | `~5 s` | Mesma coreografia contida (sem efeitos espetaculosos) |
| 4 | **Entrega 3 (UI Real)** | `5–15 s` | Clipe real da UI (`gatilho -> feedback -> resultado`) |
| 5 | **The Nudge** | `~3 s` | Onde acessar a novidade ou consultar o changelog |
| 6 | **The Lockup** | `~3 s` | Assinatura curta do produto |

Selecionar no máximo `3` entregas visíveis ao usuário a partir do diff real, mantendo refatorações internas separadas (`held_back`).

### 3.1 Ritmo Visual, Contraste e Kit Multi-Cut

- **Disciplina Editorial e Contraste Rítmico:** preservar os princípios *"clareza vence ornamento"* e *"carimbo de produto, não espetáculo"*; alternar *bursts* visuais com pausa de leitura `>= 1 s` em blocos de texto completo e aplicar atualização visual (*pattern interrupt*) a cada `2–4 s` em peças curtas para evitar telas estáticas.
- **Kit Multi-Cut (Opcional):** derivar formatos do mesmo roteiro mantendo enquadramento nativo por proporção:
  - **Hero `16:9`:** `45–60 s` (apresentação principal completa).
  - **Social Cut:** `25–30 s` (recorte direto ao ganho principal).
  - **Hook Teaser `9:16`:** `15 s` em layout vertical dedicado com zona segura inferior `>= 400 px` e área orgânica `870x1360` (proibido *center-crop* `16:9 -> 9:16`).
  - **GIF em Loop:** `6–10 s`, resolução `480p`, tamanho `< 5 MB`.

## 4. Composição FFmpeg `2:3` e Doca `libass` Isolada

Compartilhar o mesmo `.ass` (`PlayResX: 1920, PlayResY: 108`, sem `\blur`, `cwd` relativo POSIX em `ass=`, cores BGR `&H00BBGGRR` compiladas dos tokens W3C DTCG `2025.10`) em alturas estritamente pares (`yuv420p`) sem nunca sobrepor legendas à UI:

| Modo | UI Enquadrada (`[ui]`) | Doca `libass` (`[dock]`) | Encode / Áudio |
| :--- | :--- | :--- | :--- |
| **`draft` (`1280x720 @ 24 fps`)** | UI `1280x648` (slates `1280x648`) | `color=s=1280x72:r=24` (`648 + 72 = 720`) | `-preset ultrafast -crf 24`, áudio 1-pass `AAC 128k` |
| **`studio` (`1920x1080 @ 30 fps`)** | UI `1920x972` com `flags=lanczos` (slates `1920x972`) | `color=s=1920x108:r=30` (`972 + 108 = 1080`) | `-preset veryfast -crf 18 -tune animation -x264-params keyint=60:min-keyint=60:scenecut=0:deblock=-1,-1:aq-mode=2` |

Compilar cenas em paralelo com `-an`, validar paridade de `codec_name,width,height,pix_fmt,r_frame_rate,time_base,sample_aspect_ratio` via `ffprobe`, adotar acabamento **16 bpc** (ou grão sutil anti-*banding* em gradientes escuros) e unir com `-f concat -safe 0 -c:v copy`.

## 5. Áudio Contínuo PCM + Ducking Log-Domain + Masterização (`-14,0 LUFS / <= -1,0 dBTP`)

- **Stem de Voz Contínuo:** unir narrações exclusivamente em **WAV PCM 48 kHz** (`apad=whole_dur` + `atrim`; proibido concatenar AAC ou usar `-shortest`), aplicando **J-cuts/L-cuts** para antecipar ou estender transições sonoras entre cenas sem cortes secos.
- **Ducking Log-Domain:** fundir pausas `< 1,80 s` (`min_swell_pause=1.80`), aplicar rampa *raised-cosine* em dB (`-12,0 dB` livre -> `-28,0 dB` sob voz, `lookahead=0.35`, `asetnsamples=n=256`) passando o filtro por arquivo UTF-8 via `-/filter_complex` (FFmpeg `8/9+`; fallback `-filter_complex_script` no `<= 7`).
- **Masterização (`studio`):** `loudnorm` linear em 2 passagens (`I=-14.0:TP=-2.0:LRA=9.0`) -> **oversampling `4x` (`192 kHz`, `resampler=soxr`)** -> `alimiter=limit=0.7943:attack=5:release=50:asc=1:asc_level=0.5:level=disabled:latency=enabled` (**`level=disabled` obrigatório**) -> downsample `48 kHz` + `AAC 256k`.

## 6. QA em 2 Estágios e Checklist Pré-Entrega

1. **Estágio 1 — Sensor determinístico FFmpeg em passagem única:**
   - `|Δdur A/V| <= 120 ms` (`0,12 s`)
   - `ebur128=peak=true` pós-AAC: `Integrated loudness` em `-14,0 ± 0,2 LUFS` (`-14,2` a `-13,8`) e `True peak <= -1,0 dBTP`
   - Zero `blackdetect`, zero `freezedetect` fora de limites, zero `silencedetect` inesperado e detector de flicker `scdet=threshold=12.0` acusando pares separados por `<= 0,12 s` fora dos cortes planejados.
2. **Estágio 2 — Inspeção Visual (`read_file`) e Teste Mudo:**
   - Extrair folha de contato `4x3`, keyframes nativos `1920x1080` no ápice de cada cena e frames **`+450 ms` pós-clique** comprovando **zero contorno residual** de spotlight e alinhamento exato entre legenda na doca e alvo sob o cursor.
   - Executar o **Teste Mudo** (assistir sem áudio) comprovando que os slates, legendas na doca, SUI/Bento e destaques comunicam a entrega principal de forma autossuficiente.
   - Validar 3 Pilares (Verdade, Acesso, Privacidade), zero PII real, zero segredos e `git status` limpo na aplicação gravada.
