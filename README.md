# ai-harness

Harness de engenharia de software open source para **OpenBot** (IDE e CLI/2.0), versão **0.20.1** (licença [MIT](LICENSE)).

O `ai-harness` transforma qualquer repositório em um ambiente seguro e verificável para agentes: regras universais em PT-BR, skills de workflow, subagentes nativos, hooks de ciclo de vida, guardas de segurança em tempo real e gates determinísticos. A partir da v0.4.0, tudo isso é projetado **dentro do próprio repositório** por um único comando (`cli.py init`), sem depender de instalação global ([ADR-0038](docs/adr/0038-standalone-kit-and-opensource-packaging.md)).

> [!NOTE]
> Em runtime, todos os scripts do harness (`scripts/harness/`, `plugin/scripts/` e `harness/packs/`) dependem apenas da biblioteca padrão do Python (`>= 3.11`, `[project] dependencies = []`). Ferramentas como `pytest`, `ruff` e `pyright` são usadas apenas no desenvolvimento do próprio `ai-harness` via `uv`.

---

## O que mudou na v0.20.1

- **Upgrade limpo de consumidores legados e prevenção de `KeyError` em hooks aposentados:** `scripts/harness/dialect.py` passa a reconhecer os grupos de invocação aposentados pela [ADR-0065](docs/adr/0065-harness-performance-hooks-and-concurrency-isolation.md) (`RETIRED_TEMPLATE_GROUPS`) como `kit-owned`, permitindo que `cli.py init --force` remova ambos automaticamente em upgrades de consumidores `<= v0.19.x` (preservando hooks de terceiros em eventos de invocação e mantendo detecção em `check_tamper.py`), e `scripts/harness/check_structure.py` protege o acesso a `HOOK_EVENTS[event]` para reportar erro estruturado em vez de `KeyError` quando um evento aposentado ainda referencia `cli.py`.

## O que mudou na v0.20.0

- **Otimização de desempenho de CPU, gates, hooks e suíte `pytest` ([ADR-0065](docs/adr/0065-harness-performance-hooks-and-concurrency-isolation.md)):**
  - **Execução paralela e I/O reduzido em `verify.py` e sensores `stdlib`:** `scripts/harness/verify.py` passa a executar gates em paralelo (`--jobs N` / `HARNESS_VERIFY_JOBS`) com relatório determinístico, despacho direto para executáveis em `.venv` (com fallback para `uv run`), herança de `PYTHONDONTWRITEBYTECODE` e inventário compartilhado anti-spoofing `AI_HARNESS_FILE_INVENTORY` consumido por `check_secrets.py` (espelho byte-idêntico em `plugin/scripts/check_secrets.py`), `check_untrusted.py` e `check_code_risks.py`, além de otimizações em `check_structure.py`, `check_test_determinism.py` e cache de configuração em `scripts/harness/guards.py`.
  - **Latência de hooks, remoção de grupos *no-op* e isolamento em `/swarm`:** `scripts/harness/hook.py` adota importação preguiçosa de `guards`, fast-path zero-git em `resolve_stop_root` e lockfile atômico `verify-<repo_sha16>.lock` em `fast_verify`; o kit remove os grupos *no-op* de invocação (`dialect.TEMPLATE_GROUPS` / `dialect.RENDERED_EVENTS`) mantendo compatibilidade para terceiros em `dialect.KNOWN_EVENTS`; refinamento de [ADR-0009](docs/adr/0009-lock-the-bootstrap-root.md) em `scripts/harness/cli.py` isola snapshots por repositório e limpa journals expirados de outras sessões preservando recusa *fail-closed*; higiene `pytest` (`tmp_path_retention_policy = "failed"`, marcador `integration`, fixture compartilhada de sessão para exportação e execução in-process de casos repetitivos).

## O que mudou na v0.19.2

- **Resolução de workspace, diagnóstico `VALIDATOR_UNSUPPORTED` e endurecimento do `spec-board-mcp`:** `spec-board-mcp` passa a resolver a raiz na ordem `--workspace` → `SPEC_BOARD_WORKSPACE` → `CLAUDE_PROJECT_DIR` → `process.cwd()` (com `.trim()`), exibe `Workspace: <raiz>` no resumo, no painel (`data-testid="workspace-root"`) e em todos os erros, detecta validadores legados sem `--json` devolvendo `VALIDATOR_UNSUPPORTED` com raiz, script encontrado e orientação de atualização (somente após falha de parse JSON `spec-state.v1` e com inspeção limitada anti-ReDoS), confina `validate_spec.py` ao workspace via `realpath`, usa apenas Python do sistema com allowlist mínima de variáveis de ambiente e atualiza `harness/mcp-catalog.toml` + `README.md` para exemplo de consumidor em escopo `user`.
- **Mensagem clara na guarda `privileged_config` ([ADR-0064](docs/adr/0064-privileged-guard-access-message.md)):** mantém inalterado o bloqueio de Python inline com `extra_args` referenciando `.mcp.json` ou arquivos privilegiados em `scripts/harness/guards.py`, corrigindo o motivo para `shell access/modification targeting privileged ...`.

## O que mudou na v0.19.1

- **Reescrita estrita de caminhos `<alvo>/.harness/` em `.md` e endurecimento de `check_structure.py` ([ADR-0063](docs/adr/0063-strict-dotdir-markdown-rewrite-and-structure-gate.md)):** `init.py` passa a reescrever caminhos `<alvo>/.harness/` (incluindo `harness/mcp-catalog.toml`, `harness/packs/` e `harness/baseline.json`) e, no dialeto Claude, `.claude/rules/{core,project}/` nos `.md` instalados preservando `scripts/harness/cli.py init`, `<ai-harness>/...`, `origin/main:...` e citações legadas em `adocao.md`; o `CLAUDE.md` global do plugin (`<espelho>/plugin/rules/CLAUDE.md`) reconhece ambos os layouts (`verify.py`); `check_structure.py` remove a tolerância `_dotdir_equivalent_exists` e passa a reprovar caminhos legados em `.md` `kit-owned` de consumidores `<alvo>/.harness/`.
- **Migração seletiva de `anti-patterns.md` (Opção A) e baseline PBIP (`K-02`/`K-03`):** o exportador Claude atualiza `paths:` apenas na migração flat→project com entrada única igual ao filtro legado plano (`anti-patterns.md` fora de `project/`, preservando filtros customizados como `projetos-power-bi` e emitindo apenas `WARNING:` se já migrado pós-`v0.18.0`); `init.py` migra `<alvo>/harness/pbip-sanity-baseline.json` atomicamente sem sobrescrever nem apagar legado divergente, e `check_pbip_sanity.py` mantém fallback somente leitura com aviso em `stderr` (`--write-baseline` sempre em `<alvo>/.harness/`).

## O que mudou na v0.19.0

- **Catálogo MCP declarativo, recomendação opt-in e auditoria passiva ([ADR-0062](docs/adr/0062-mcp-catalog-and-spec-board.md)):** adiciona `harness/mcp-catalog.toml` (11 servidores curados *First-Party First*), `scripts/harness/mcp_catalog.py` (`stdlib-only`, compatível com `<alvo>/.harness/` e `harness/`), recomendações `recommended_mcps` + `trifecta_audit` em `cli.py init --recommend --json` sem escrita de configurações MCP (`MCP09`), projeção de `<alvo>/.harness/mcp-catalog.toml` em `init.py`, gate estático `check_mcp_catalog` em `check_structure.py` e auditoria passiva offline (`--include-user-mcp`) em `doctor.py`.
- **Núcleo `spec-state.v1` cross-repo e pacote companheiro `spec-board-mcp` (`v0.4.0`):** `validate_spec.py --json` emite estado estruturado das specs (fases, dupla trava `sensor`/`human`, tarefas `[-]`/`[x]`/`[ ]`, `executor`/`waitingHuman`, `riskTier` *fail-closed* `P1..P5`, `crossRepo`, `handoffOrigin`/`peerSpec` e `sync` offline), alimentando o servidor MCP `stdio` isolado `packages/spec-board-mcp/` (UI `v0.4.0` single-file `ui://spec-board/app.html` Carbon Neutro Dark/Light + Okabe-Ito WCAG 2.2 AA, 22 ícones Duotone SVG, DAG interativo `swimlanes`/`compact`, 4 abas + atalhos `1`–`4`, auto-poll `2000ms` por `snapshotSignature` sob CSP *default-deny*, excluído das exportações e validado pelo gate `spec-board-mcp`).

## O que mudou na v0.18.0

- **Layout consolidado `<alvo>/.harness/` para repositórios consumidores ([ADR-0061](docs/adr/0061-harness-dotdir-layout.md)):** `cli.py init` passa a projetar toda a infraestrutura do kit sob `<alvo>/.harness/` (`config.toml`, `core.toml`, `baseline.json`, `catalog.toml`, `runtime/` sem `init.py`/`catalog.py` e `packs/<pack>/` sem `rules/` duplicado), mantendo `scripts/harness/`, `harness/`, `harness.toml` e `plugin/` intactos na fonte canônica e detectando o layout dinamicamente via `Layout` em `scripts/harness/config.py`.
- **Migração segura por allowlist e paridade nos 3 dialetos:** migra consumidores legados preservando comentários de `harness.toml` -> `<alvo>/.harness/config.toml` e hooks de terceiros, omitindo `docs/adr/0000-template.md` no Perfil 1, organizando `.claude/rules/{core,packs,project}/` recursivamente com hooks ancorados em `${CLAUDE_PROJECT_DIR}/.harness/...`, atualizando o workflow OpenBot para `<alvo>/.harness/runtime/`, adicionando `--exclude .harness` nos gates `ruff` do pack `python` e sincronizando a versão para `0.18.0`.

## O que mudou na v0.17.0

- **Aposentadoria dos `5` especialistas globais e catálogo com `49` skills / `5` subagentes ([ADR-0060](docs/adr/0060-retire-global-specialist-agents.md)):** remove os `5` subagentes especialistas globais (`*-architect`) de `plugin/agents/` e `GLOBAL_AGENT_NAMES`, cria as skills de constelação `azure-terraform-waf` e `anthropic-claude-api` (`24` `constellation`, `15` `standalone`), migra sem perda técnica os conteúdos exclusivos para `medallion-lakeflow`, `spark-delta-optimization`, `dataops-ci-cd`, `powerbi-pbip-tmdl` e `pipeline-ci-cd` com subpastas `references/`, e adiciona/atualiza `7` regras de packs com ponteiros explícitos.
- **Especialistas locais e paridade nos exportadores:** reorienta `create-specialist` exclusivamente para `.agents/agents/<dominio>-architect.md` (sem exigir `[agents].allow_override`), atualiza exportadores Claude Code e OpenBot para `49` skills, `5` subagentes e versão `0.17.0`.

## O que mudou na v0.16.0

- **Fluxo multi-repositório de auditoria e entrega ([ADR-0059](docs/adr/0059-ecosystem-audit-and-delivery-workflow.md)):** adiciona [plugin/scripts/ecosystem_ops.py](plugin/scripts/ecosystem_ops.py) (`stdlib-only`: `gh-issues` com `--gh-user` em memória e sanitização `[UNTRUSTED-GITHUB-DATA]`/anti-EchoLeak/`[REDACTED]`, `git-parity` somente leitura, `batch-plan` com detecção de *hotspots* *single-writer* e ordem topológica, e `cleanup-worktrees` com `--dry-run` padrão) e as 2 skills `standalone` `ecosystem-audit-triage` e `ecosystem-delivery-orchestrator`.
- **Catálogo (`47` skills / `15` `standalone`) e paridade nos exportadores:** registra ambas em `harness/catalog.toml` com detecção exclusiva por `<alvo>/docs/context/ecosystem-contracts.md` (`CORE_SKILL_NAMES` intacto em `6`), sincroniza `plugin/rules/AGENTS.md`, `harness-setup`, `plugin/plugin.json`, `docs/CATALOG.md` e `README.md`, e atualiza os exportadores Claude Code e OpenBot para a versão `0.16.0` sem vazamentos.

## O que mudou na v0.15.1

- **Transporte nativo Claude Desktop no `spec_sync.py` (`desktop_session`) com fallback CLI:** `dispatch --transport claude` passa a emitir o bloco sanitizado `desktop_session` (`initiation: "user_asked"`, `title`, `name`, `context: "fresh"`, `target_repo`, `cwd`, `use_worktree: true`, `wake_when_done: true`, `prompt` e `background >= 80` caracteres sem segredos ou código-fonte), preservando `"command": "claude --print ..."` e `resume-hint` (`claude --resume <session_id>` + `SendMessage(to=local_...)` quando aplicável).
- **Tradução das skills `spec-driven` e `cross-repo-handoff` e promoção *in-place*:** prioriza `ToolSearch` + `mcp__ccd_session__start_session` / `SendMessage` (`local_<uuid>`) com fallback automático para CLI puro, adiciona guardrails `LLM01` (`conferido_por_esta_sessao: false` + `spec_sync.py parity`) e anti-perda de worktree (proibindo `mcp__ccd_session_mgmt__archive_session` antes de confirmação explícita pós-push/PR/merge), além da diretiva de promoção *in-place* de specs em `plugin/skills/spec-driven/SKILL.md` e bump sincronizado para `0.15.1`.

## O que mudou na v0.14.0

- **Specs cross-repo híbridas/federadas, Selagem JCS em Dois Tempos e `--risk-tier` *fail-closed* ([ADR-0058](docs/adr/0058-cross-repo-spec-and-human-dag.md)):** evolui `[ecosystem]` em `scripts/harness/config.py` e `scripts/harness/doctor.py` (`.spec-lock.json`); adiciona em `scripts/harness/validate_spec.py` (espelho byte-idêntico em `plugin/scripts/validate_spec.py`) esquemas `spec.meta.json` / `.spec-lock.json`, digest canônico `stdlib-only` `jcs-sha256-v1`, `--emit-handoff` (`<= 1500` tokens sem caminhos locais/EchoLeak), `--seal-lock`, proteção contra drift de índice gerado e classificador `--risk-tier` (`TIER_1_HOTL` apenas para consumidor confinado ou `rollout` pós-canário com `P1..P5` verdes).
- **Runtime enxuto no `spec_sync.py` e nós humanos `- _Executor: humano_` (`WAITING_HUMAN`):** integra `--spec-meta` e `--contract-digest` em [plugin/scripts/spec_sync.py](plugin/scripts/spec_sync.py) mantendo esquema v1; introduz `Task.executor`, guarda de sincronia de tarefas `[x]` e pausa explícita `WAITING_HUMAN` (exit code `3` no DAG OpenBot sem consumir retentativas anti-loop), com diretivas inline em `spec-driven`, `cross-repo-handoff`, subagentes e bump sincronizado para `0.14.0` nos manifestos e exportadores Claude Code / OpenBot.

## O que mudou na v0.13.0

- **Skill `frontend-visual-craft` e endurecimento do pack `web-ui` ([ADR-0056](docs/adr/0056-frontend-visual-craft-skill-and-web-ui-hardening.md)):** adiciona a skill de constelação `frontend-visual-craft` (6 pilares objetivos de composição por formato, tipografia fluida segura para zoom, corte de ornamentos não-interativos, paleta DTCG `oklch`/WCAG/Dark Mode, higiene de motion/copy sem `transition: all`, mídia própria e crítica visual em `1280x800` e `390x844` integrada a `verify-app` e `playwright-edge-synthetic` com guardas `LLM01`/`LLM02`) e uma ponte enxuta em `harness/packs/web-ui/rules/ui_ux_design.md`.
- **Catálogo (`45` skills / `22` `constellation`) e paridade nos exportadores:** registra `frontend-visual-craft` em `harness/packs/web-ui/pack.toml` e `harness/catalog.toml`, sincroniza `plugin/plugin.json`, `docs/CATALOG.md`, `README.md` e `harness-setup` para `45` skills e atualiza os exportadores Claude Code e OpenBot para a versão `0.13.0` sem vazamentos entre plataformas.

## O que mudou na v0.12.1

- **Motion Graphics nas skills de vídeo (`product-video-tutorial` e `changelog-patch-notes`):** incorpora núcleo de física M3E (*Spatial Springs* vs. *Effects Springs* `ζ = 1,0`, `transform-origin`, pico de SFX), motion graphics nativos HTML/CSS/SVG com fallback `PNG` estático, *stagger* de `4–6` frames, Bento Grids, Simplified UI (`SUI`), gráficos progressivos e SVG animado, mantendo exatamente `44` skills e `external_requirements` inalterado.
- **Módulos programáticos isolados, ritmo, Kit Multi-Cut e QA:** define matriz opcional de módulos externos (`Remotion`, `HyperFrames`/`Revideo`, `Mermaid`, `Manim CE`) exclusivamente em segmentos `CFR` isolados ou `.otio` (proibido sobrepor `VFR`), ritmo visual, acabamento `16 bpc`, `J-cuts`/`L-cuts`, Kit Multi-Cut (`16:9`, `9:16`, GIF `480p`) e `Teste Mudo` no Estágio 2 de QA, cobertos por testes determinísticos em `tests/harness/test_product_video_skill.py`.

## O que mudou na v0.12.0

- **Sincronização determinística entre sessões (`synced-spec-handoff`, [ADR-0054](docs/adr/0054-synced-spec-handoff-and-session-ledger.md)):** adiciona o utilitário `stdlib-only` [plugin/scripts/spec_sync.py](plugin/scripts/spec_sync.py) com Sync Ledger JSON local fora do Git, watcher zero-token compatível com `modo hookless`, validação criptográfica em disco (`parity` -> `PARITY VALID`), despacho loopback com política anti-SSRF, fallback `resume-hint` e fechamento coordenado de PRs com cross-reference mútua.
- **Enriquecimento cirúrgico e paridade nos exportadores:** atualiza `spec-driven`, `cross-repo-handoff` e `git-worktree-flow` preservando exatamente 44 skills e o Core Bundle, com adaptação estrutural via `_must_replace` nos exportadores Claude Code e OpenBot e zero vazamentos entre plataformas.

## O que mudou na v0.11.0

- **Evolução da guarda `subagent_routing`:** amplia o suporte a modelos leves explícitos mantendo o bloqueio estrito de variantes `xhigh`/`extra`, `inherit` e modelos pesados.

## O que mudou na v0.10.0

- **Gates offline `stdlib-only` e validação real de `VEREDITO: PASS` ([ADR-0052](docs/adr/0052-post-audit-hardening-controls.md)):** adiciona `py-alembic` (`check_alembic_migrations.py`) e `github-workflows-lint` (`check_github_workflows.py`), além da verificação do marcador real `VEREDITO: PASS` em `validate_spec.py` (espelhada em `plugin/scripts/validate_spec.py`, com `LEGACY_EXEMPT_SPECS` congelada nas 4 specs legadas).
- **Hardening de regras e skills:** reforça fixtures brutas anonimizadas, Tailwind v4 `@layer components` e smoke visual Playwright (`1280x800`/`390x844`), checklist Terraform (`tf-format` opt-in), inventário `app.routes` Web-BFF, sidecars `.sha256` dinâmicos com `COPY` de `contracts/*.schema.json` e override Node monorepo em `harness.toml`.
- **Correções em guardas e linters offline:** elimina falsos positivos de `plan.json` em `terraform_guard.py` (`effective_cwd`/`git show <ref>:`/`env -C` em `_skip_wrappers` e globs/subshell), fecha bypasses de *flow mapping*/case-sensitivity/permissões em `check_github_workflows.py` e detecta ciclos desconexos em `check_alembic_migrations.py`.

## O que mudou na v0.9.0

- **Frontmatter nativo `model:` e validação `AGENT_MODELS`:** os 4 subagentes de tier fixo declaram o modelo no frontmatter (`researcher` em `flash`; `planner`, `code-reviewer` e `security-auditor` em `inherit`), validados em `check_structure.py`, com tradução contextual nos exportadores.
- **Independência na revisão de Tier 2:** reforça que sessões no mesmo contexto não substituem a revisão independente (`code-reviewer` + `security-auditor`) no Tier 2.

## O que mudou na v0.8.0

- **Gate fail-safe `fullyIdle` no hook `Stop` ([ADR-0050](docs/adr/0050-stop-hook-fully-idle-gate.md)):** evita disparar `verify --fast` enquanto o agente aguarda *background tasks* ou subagentes (`modo hookless`), preservando `mutated-<sid>.flag` e `stop-<sid>.count` até o `Stop` final, além de paridade no exportador Claude Code e diretriz para `NotificationTimeoutSeconds` em comandos longos.

## O que mudou na v0.7.0

- **Pack `release-craft` e Trava de Versionamento ([ADR-0048](docs/adr/0048-release-craft-pack-and-product-video-skill.md), [ADR-0049](docs/adr/0049-release-version-bump-gate.md)):** adiciona o pack opt-in `release-craft` (`conventional-commits-pr`, `changelog-patch-notes`) com detecção por `CHANGELOG.md` mantendo Perfil `1` e os gates `changelog-sanity` (`--check-version-sync`) e `version-bump` (`--require-bump`), impedindo entregas `feat`/`fix`/novos packs-skills sem atualização sincronizada de SemVer e manifestos (`KIT_VERSION = "0.7.0"`).
- **Skill universal `product-video-tutorial` em 2 camadas:** separa motor determinístico (`--mode draft` gratuito com `edge-tts WordBoundary` -> gate humano -> `--mode studio` Vertex AI ADC, Fitts, `Arrival-Anchored at_word`, FFmpeg `2:3` + doca `libass`, `-14,0 LUFS`) de adapters multi-superfície (`React/SPA`, `Streamlit`, `Power BI`) e perfil `.video-harness/` (W3C DTCG `2025.10`), composta com `changelog-patch-notes`.
- **Campo `external_requirements` no catálogo:** permite declarar dependências externas opcionais por skill em `harness/catalog.toml` (`--catalog` JSON/texto) mantendo `doctor.py` 100% offline.
- **15 packs coesos e 44 skills:** catálogo declarativo ampliado (`harness/catalog.toml`), com exportação validada para Claude Code e OpenBot.

---

## Como a arquitetura funciona

| Superfície | Origem no repo | Onde atua | O que entrega |
| :--- | :--- | :--- | :--- |
| **Kit Local (standalone)** | `scripts/harness/` + `harness/` + `plugin/` | Cada repositório alvo, via `cli.py init` | Core Bundle e packs em `<alvo>/.agents/`, gate de CI em `.github/workflows/harness-verify.yml`, motor DAG (`dag_runner.py`), baseline `<alvo>/.harness/core.toml`, `<alvo>/.harness/runtime/` (`check_tamper.py` + `<alvo>/.harness/baseline.json`, `verify.py`) e config `<alvo>/.harness/config.toml` ([ADR-0061](docs/adr/0061-harness-dotdir-layout.md)). É o modo principal. |
| **Plugin Global (opcional)** | `plugin/` | `/data/OpenBot/Shared/ai-harness-openbot/` | Catálogo completo: regras universais, 49 skills, 5 subagentes e scripts auxiliares (`check_secrets.py`, `validate_spec.py`, `pr_via_rest_api.py`). **Não** injeta CI gate nem altera `mcp_config.json`. |

O `plugin/` é a fonte única do conteúdo: `init` copia dele apenas o Core Bundle e o que os packs escolhidos declaram, mantendo cada projeto enxuto. Não há sincronização automática entre repositórios por CI ou GitHub App; atualizar o kit é sempre uma reexecução explícita de `cli.py init --force`.

### Core Bundle (projetado em todo repositório)

| Tipo | Itens |
| :--- | :--- |
| Regras (`4`) | `security.md`, `ai-security.md`, `behavior.md`, `testing.md` |
| Subagentes (`5`) | `researcher`, `planner`, `implementer`, `code-reviewer`, `security-auditor` |
| Skills (`6`) | `spec-fast-track`, `spec-driven`, `review`, `fix-bug`, `write-tests`, `git-worktree-flow` |

As camadas de contexto da [ADR-0016](docs/adr/0016-repository-context-profiles.md) são preservadas no repositório consumidor: camada quente (`AGENTS.md` + regras do projeto), morna (regras de packs + skills) e fria (subagentes, `docs/adr/` e `specs/`).

---

## Estrutura do repositório

| Caminho | Finalidade |
| :--- | :--- |
| `plugin/` | Catálogo distribuível: `plugin/plugin.json`, `plugin/rules/`, `plugin/skills/` (49), `plugin/agents/` (5) e `plugin/scripts/`. |
| `scripts/harness/` | Runtime `stdlib-only`: CLI, dispatcher de hooks (`hook.py`), guardas (`guards.py`), scanners, `catalog.py`, `verify.py`, `doctor.py`, `check_tamper.py` e `init.py`. |
| `harness/core.toml` | Baseline obrigatório com `required_gates` e `required_guards`, mesclado antes do `harness.toml` de cada projeto ([ADR-0011](docs/adr/0011-split-core-and-project-config.md)). |
| `harness/catalog.toml` | Manifesto declarativo de perfis (`1..3`), packs e skills (`core`, `profile`, `constellation`, `standalone`, `meta`), validado por `check_structure.py`. |
| `harness/baseline.json` | Hashes SHA-256 (LF) dos arquivos protegidos do kit para detecção de adulteração ([ADR-0014](docs/adr/0014-tamper-detection-baseline.md)). |
| `harness/templates/` | Sementes `project-owned` usadas pelo `init.py` (`AGENTS.md`, `harness.toml`, `harness-verify.yml`, `product.md`, `tech.md`, `structure.md`, `anti-patterns.md`, `links.txt`). |
| `harness/packs/` | 15 packs opt-in por stack: `python`, `node`, `web-ui`, `web-bff`, `research-guard`, `data-engineering`, `data-contracts`, `api-contracts`, `bi-pbip`, `terraform`, `azure-cloud`, `ai-engineering`, `github`, `release-craft` e `chatbot-agents`. |
| `harness.toml` | Configuração deste repositório: gates do grupo `harness` e escopo dos scanners locais. |
| `workflows/spec_dag_runner.py` | Entrypoint `run_workflow` para execução DAG Nível 2 (`specs/<feature>/tasks.md`) com SQLite compartilhado. |
| `docs/` | Decisões arquiteturais (`docs/adr/`), [guia de setup](docs/agent-setup.md), [princípios](docs/harness-principles.md) e [modelo de ameaças](docs/llm-threat-model.md). |
| `specs/` | Especificações `spec-driven`, uma pasta por feature (`requirements.md`, `design.md`, `tasks.md`, `progress.md`). |
| `tests/` | Suíte determinística (`tests/harness/`) e fixtures (`tests/fixtures/`), sem rede real, relógio real ou `sleep`. |

---

## Guia rápido de uso

### Onboarding em 1 Prompt (Agent-First)

Para configurar qualquer repositório com **1 prompt** ao agente (usando `--recommend`, `--profile`, `--packs` e `--skills`), siga o roteiro de [INSTALL_WITH_AGENT.md](INSTALL_WITH_AGENT.md) e consulte as opções completas em [docs/CATALOG.md](docs/CATALOG.md):

```powershell
# Inspecionar sinais do projeto e obter recomendação determinística
python scripts\harness\cli.py init --recommend --target <caminho-do-projeto> --json
```

### 1. Instalar o kit em um repositório (`cli.py init`)

A partir de um clone deste repositório, simule primeiro com `--dry-run` e depois aplique com o perfil, packs e skills da stack do projeto:

```powershell
# Simular sem gravar arquivos
python scripts\harness\cli.py init --target <caminho-do-projeto> --profile 2 --packs python --dry-run

# Instalar o kit + perfil + packs escolhidos (e skills avulsas opcionais)
python scripts\harness\cli.py init --target <caminho-do-projeto> --profile 2 --packs python,web-bff --skills verify-app

# Atualizar arquivos kit-owned preservando o config existente (e migrando legado para .harness/config.toml)
python scripts\harness\cli.py init --target <caminho-do-projeto> --force
```

O plano inteiro é calculado e validado antes da primeira escrita: pedido inválido ou conflito não grava nada. No destino (`<alvo>`), tudo fica consolidado sob `<alvo>/.harness/`, `<alvo>/.agents/` e `AGENTS.md` (sem pastas `scripts/` ou `harness/` na raiz), dividido em três grupos:

- **`kit-owned`** (atualizáveis com `--force`; conflito aborta sem `--force`): `<alvo>/.harness/runtime/`, `<alvo>/.harness/core.toml`, `<alvo>/.harness/baseline.json`, `<alvo>/.harness/catalog.toml`, Core Bundle em `<alvo>/.agents/{rules,agents,skills}/`, pastas dos packs em `<alvo>/.harness/packs/` e regras/skills/subagentes dos packs em `<alvo>/.agents/`.
- **`project-owned`** (criados uma vez e nunca sobrescritos, nem com `--force`): `AGENTS.md`, `<alvo>/.harness/config.toml` (migrado byte a byte de `harness.toml` legado se existir), `.github/workflows/harness-verify.yml`, `<alvo>/.agents/rules/{product,tech,structure,anti-patterns}.md`, `docs/adr/0000-template.md` (nos Perfis 2 e 3) e `<alvo>/docs/links.txt` (quando `research-guard` está selecionado). Sementes listadas em `[init] skip_templates` de `<alvo>/.harness/config.toml` são puladas.

Depois do `init`, rode no repositório alvo `python .harness/runtime/doctor.py` para conferir versão, Core Bundle e packs, e `python .harness/runtime/verify.py` para executar os gates.

### 2. Sincronizar o Repositório Compartilhado (`/data/OpenBot/Shared/ai-harness-openbot`)

No ambiente **OpenBot**, sincronize esta árvore exportada em `/data/OpenBot/Shared/ai-harness-openbot` como referência compartilhada única de regras, 49 skills (incluindo `verify-app`), 5 subagentes (`.agents/agents/`, `plugin/agents/` e `claude/agents/` para runtime Claude Code), kit local (`scripts/harness/`) e orquestrador DAG (`workflows/spec_dag_runner.py`).

### 3. Desenvolver e verificar dentro deste repositório

Pré-requisito: `uv` + Python `>= 3.11`.

```powershell
uv sync
```

| Objetivo | Comando |
| :--- | :--- |
| Gate rápido (entre tarefas) | `uv run python scripts/harness/verify.py --fast` |
| Gate completo (conclusão) | `uv run python scripts/harness/verify.py` |
| Apenas um grupo de gates | `uv run python scripts/harness/verify.py --group core` |
| Diagnóstico do ambiente | `uv run python scripts/harness/doctor.py` |
| Integridade SHA-256 dos controles | `uv run python scripts/harness/check_tamper.py` |
| Suíte de testes | `uv run pytest` |
| Lint e formatação | `uv run ruff check .` e `uv run ruff format --check .` |
| Checagem de tipos estrita | `uv run pyright` |
| Validação das specs | `uv run python scripts/harness/validate_spec.py --all` |
| Estrutura do harness e do `plugin/` | `uv run python scripts/harness/check_structure.py` |

`verify.py` executa os gates de `harness/core.toml` e `harness.toml` em ordem, para na primeira falha e imprime o gate, a saída relevante e a dica de correção. Gates com `requires_glob` sem arquivo correspondente aparecem como `SKIPPED`.

---

## Controles, guardas e packs

### Modo Hookless e CI-First OpenBot (`workflows/spec_dag_runner.py` e `.github/workflows/harness-verify.yml`)
- **Sem hooks locais bloqueantes:** `scripts/harness/dialect.py` opera em modo hookless (`HOOKS_REL = ""`, `IS_HOOKLESS = True`); não há arquivo local de hooks nem interceptação local bloqueante de ferramentas.
- **Orquestração DAG Nível 2 (`workflows/spec_dag_runner.py`):** executa `specs/<feature>/tasks.md` em ondas topológicas via `scripts/harness/dag_runner.py` com semáforo `1..4` workers (padrão `2`), escalonamento `flash` -> `pro` -> `ANTI_LOOP_BLOCKED`, persistência SQLite (`harness_tasks` / `harness_verdicts` vinculados a `commit_sha`) e detecção *Ratchet*.
- **Integridade SHA-256 (`scripts/harness/check_tamper.py`):** valida hashes LF-normalizados de `harness/core.toml` e `scripts/harness/*.py` contra `harness/baseline.json`.
- **Gate de CI projetado (`harness/templates/harness-verify.yml`):** `cli.py init` grava `.github/workflows/harness-verify.yml` com `permissions: contents: read`, Actions fixadas por SHA-40 e zero secrets, executando `python .harness/runtime/check_tamper.py` e `python .harness/runtime/verify.py`.

### Gates obrigatórios (`harness/core.toml`)

`secrets`, `untrusted`, `controls`, `code-risks`, `specs` e `structure`, todos `fast = true`. Neste repositório, o `harness.toml` acrescenta o grupo `harness`: `ruff-format`, `ruff-lint`, `pyright`, `pytest` e `test-determinism`.

### Packs opt-in (`harness/packs/`)

| Pack | Regras | Skills e subagentes | Gates / hooks |
| :--- | :--- | :--- | :--- |
| `python` | `python.md` | — | `py-format`, `py-lint` (`ruff`), `py-types` (`pyright`), `py-tests` (`pytest`), `py-audit`, `py-determinism` e `py-comments` (AST). |
| `node` | `node.md` | — | `node-lint`, `node-types`, `node-tests` e `node-audit` via scripts do `package.json`. |
| `web-ui` | `ui_ux_design.md` | `dtcg-design-tokens`, `dataviz-accessibility-darkmode`, `frontend-visual-craft` | Sem gates; WCAG 2.2 AA e Core Web Vitals. |
| `web-bff` | `web-bff.md` | `modular-monolith-bff`, `auth-bff-oauth` | Sem gates; fronteira BFF, OAuth/OIDC com cookies `__Host-`, CSRF e monólito modular. |
| `research-guard` | `research-policy.md` | — | Política declarativa (`research-policy.md`) restringindo consulta a `docs/` e sites autorizados em `<alvo>/docs/links.txt` (modelo em `harness/templates/links.txt`), sem hook local. |
| `data-engineering` | `data-engineering.md` | `medallion-lakeflow`, `spark-delta-optimization` | `spark-antipatterns` (AST PySpark/Delta). |
| `data-contracts` | `data-contracts.md` | `data-contracts-odcs`, `schema-drift-gatekeeper` | Sem gates; contratos ODCS declarativos e prevenção de *schema drift*. |
| `api-contracts` | `api-contracts.md` | `json-schema-cross-repo`, `openapi-contract-first`, `cross-repo-handoff` | `contract-hashes` (SHA-256 LF-normalizado de esquemas e `[ecosystem].contracts`). |
| `bi-pbip` | `bi-pbip.md` | `powerbi-pbip-tmdl`, `dataviz-accessibility-darkmode` | `pbip-sanity` (estrutura PBIR/`$schema`, lint DAX/BPA, indentação TMDL e PII em filtros JSON). |
| `terraform` | `terraform.md` | `terraform-iac` | `terraform-sanity` (análise estática `.tf`) e guardrails declarativos contra comandos mutantes e leitura de `.tfstate`/`.tfvars`, sem hook local. |
| `azure-cloud` | `azure-cloud.md` | `entra-fabric-oidc`, `azure-terraform-waf` | Sem gates; Azure (WAF/CAF), Terraform AVM, Entra ID e Microsoft Fabric com OIDC sem segredos estáticos. |
| `ai-engineering` | `ai-engineering.md` | `anthropic-claude-api`, `mcp-governance`, `secure-rag-design` | Sem gates; API Anthropic Claude, governança MCP e RAG seguro. |
| `github` | `github.md` | `pipeline-ci-cd` | Sem gates; CI/CD com OIDC e Actions fixadas por SHA. |
| `release-craft` | `release-craft.md` | `conventional-commits-pr`, `changelog-patch-notes` | `changelog-sanity` (Keep a Changelog EN/PT-BR + SemVer em `CHANGELOG.md`). |
| `chatbot-agents` | `chatbot-agents.md` | `chatbot-context-memory`, `chatbot-agent-loop`, `chatbot-protocols-hitl`, `chatbot-evals-llmops`, `mcp-governance`, `secure-rag-design` | Sem gates; *context engineering*, loop durável, MCP/AG-UI, CaMeL e `pass^k`. |

---

## Fluxo de trabalho com o agente

O roteamento em tiers ([ADR-0015](docs/adr/0015-domain-packs-and-3-tier-routing.md)) usa as skills do Core Bundle:

- **Tier 0 (micro):** edição direta + `verify --fast` + inspeção do diff.
- **Tier 1 (`spec-fast-track`):** plano curto no chat, delegação ao `researcher`/`implementer` em modelo leve e `verify --fast`.
- **Tier 2 (`spec-driven`):** feature, contrato, arquitetura, segurança ou mais de 5 arquivos seguem `specs/<feature>/` (`Specify -> Design -> Tasks -> Implement`), gate completo e revisão por `code-reviewer` (+ `security-auditor` em superfície sensível).
- **Bugs (`fix-bug`):** começam por um teste de regressão que falha primeiro.
- **Git (`git-worktree-flow`):** toda edição em branch `feat|fix|chore/<slug>`, com worktree `../wt-<repo>-<slug>` opcional; abrir PR só com confirmação humana.

---

## Governança e documentos de referência

- **Raiz de recuperação ([ADR-0009](docs/adr/0009-lock-the-bootstrap-root.md)):** `scripts/harness/cli.py` é protegido contra edição por agentes; ajustes intencionais são feitos pelo humano fora da sessão, seguidos de `uv run python scripts/harness/check_tamper.py --update` e `uv run python scripts/harness/verify.py`.
- **Mudança de controle:** desativar ou enfraquecer hooks, guardas ou gates exige ADR em `docs/adr/` no mesmo conjunto de mudanças.
- **Documentação completa:** [AGENTS.md](AGENTS.md), [docs/agent-setup.md](docs/agent-setup.md), [docs/harness-principles.md](docs/harness-principles.md), [docs/llm-threat-model.md](docs/llm-threat-model.md) e as ADRs em `docs/adr/`.
