# ADR-0059: Fluxo Multi-Repositório de Auditoria e Entrega (`ecosystem-audit-triage` e `ecosystem-delivery-orchestrator`)

- Status: Accepted
- Date: 2026-12-22

## Contexto

Equipes que mantêm ecossistemas multi-repositório (aplicação, infraestrutura como código e contratos compartilhados) precisam auditar issues abertas, verificar paridade Git local/remota, calibrar achados por severidade e impacto FinOps, separar entregas de código e infraestrutura evitando colisão de arquivos e executar entregas em worktrees isoladas sem vazar tokens nem alterar a conta global do GitHub CLI. Embora o `ai-harness` já forneça skills atômicas por repositório (`git-worktree-flow`, `fix-bug`, `write-tests`, `cross-repo-handoff`, `review`, `terraform-iac`, `changelog-patch-notes` e `product-video-tutorial`), faltava uma camada determinística de operação e um fluxo padronizado de ponta a ponta para ecossistemas multi-repositório.

Também era indispensável evitar falsos positivos na recomendação de `scripts/harness/cli.py init --recommend` em repositórios individuais que apenas contenham `.github/`, preservar intactos `CORE_SKILL_NAMES` (`6` skills `core`) e os `15` packs existentes, garantir paridade completa nos exportadores unidirecionais (`tools/export_claude.py` e `tools/export_openbot.py`) e manter os limites de integridade e recuperação ([ADR-0009](0009-lock-the-bootstrap-root.md), [ADR-0014](0014-tamper-detection-baseline.md), [ADR-0049](0049-release-version-bump-gate.md)).

## Decisão

1. **Arquitetura da Opção A (`plugin/scripts/ecosystem_ops.py` + 2 skills `standalone` componíveis):**
   - Criar `plugin/scripts/ecosystem_ops.py` em Python `>= 3.11` estritamente `stdlib-only` (zero dependências de terceiros, `LLM03`), 100% agnóstico de plataforma e com injeção de runner para testes determinísticos offline, expondo 4 subcomandos: `gh-issues`, `git-parity`, `batch-plan` e `cleanup-worktrees`.
   - Criar duas skills `standalone` componíveis e orientadas por referências em `plugin/skills/`:
     - `ecosystem-audit-triage` (`SKILL.md` + `references/severity-and-finops-calibration.md` e `references/candidates-schema.md`): fase estritamente *read-only* de coleta (`gh-issues`, `git-parity`), calibração `P0`–`P3`/FinOps e emissão de `audit-candidates.json` (`schema_version = "1.0"`).
     - `ecosystem-delivery-orchestrator` (`SKILL.md` + `references/platform-orchestration.md` e `references/rollout-and-cloud-safety.md`): fase de entrega que compõe sem duplicar `ecosystem-audit-triage`, `git-worktree-flow`, `fix-bug`, `write-tests`, `cross-repo-handoff`, `review`, `terraform-iac`, `changelog-patch-notes` e `product-video-tutorial`, separando Lote 1 (`code`) e Lote 2 (`iac`) via `batch-plan` e encerrando com `cleanup-worktrees`.
   - Manter `6` skills `core` (`CORE_SKILL_NAMES`) e os `15` packs inalterados, elevando o catálogo declarativo em `harness/catalog.toml` para `47` skills totais (`6` `core`, `3` `profile`, `22` `constellation`, `15` `standalone`, `1` `meta`), adicionando 1 linha no mapa de `plugin/rules/AGENTS.md` (`< 24000` bytes) e atualizando `plugin/skills/harness-setup/SKILL.md`.

2. **Detecção determinística sem falso positivo (`docs/context/ecosystem-contracts.md`):**
   - Registrar `detect_hints = ["docs/context/ecosystem-contracts.md"]` e `external_requirements = ["gh (opcional)", "terraform (opcional)"]` com `min_profile = 2` e `composes_with` bidirecional (incluindo `cross-repo-handoff`), sem incluir `.github/` em `detect_hints` e sem editar `scripts/harness/catalog.py`.
   - `_match_skill_hint` em `scripts/harness/catalog.py` já avalia `docs/context/ecosystem-contracts.md` exatamente contra `signals.rel_files`, recomendando as novas skills apenas em ecossistemas multi-repositório reais e evitando falsos positivos em repositórios individuais.

3. **Controles OWASP LLM / ASI / MCP aplicados:**
   - **`LLM01` / `ASI01`:** `ecosystem_ops.py` remove controles ASCII, bidirecionais e BOM, escapa delimitadores forjados e envolve todo texto externo do GitHub (`title`, `body`, `labels`, `description`) em `[UNTRUSTED-GITHUB-DATA]`...`[/UNTRUSTED-GITHUB-DATA]`; as skills tratam conteúdo do GitHub como dado não confiável.
   - **`LLM02` / EchoLeak:** `--gh-user` resolve credenciais apenas em memória via `gh auth token --user <user>` (nunca executa `gh auth switch` nem altera `~/.config/gh/hosts.yml`), injeta `GH_TOKEN` somente no `env` do subprocesso, redige ocorrências literais e URL-encoded para `[REDACTED]`, neutraliza padrões EchoLeak (`![...](http...)`, `<iframe`, `<script`, `<img`) e proíbe PII real em relatórios e fixtures.
   - **`LLM03`:** utilitário 100% `stdlib-only` e `pyproject.toml` / `uv.lock` sem novas dependências.
   - **`LLM05` / `ASI05`:** validação estrita por regex de slugs `--repos` e `--gh-user`, execução exclusivamente por lista `argv` com `shell=False` e timeout explícito, rejeição de symlinks/traversal/caminhos absolutos e `cleanup-worktrees` em `--dry-run` por padrão executando sob `--apply` apenas `git worktree remove` e `git branch -d` (nunca `git branch -D` nem `shutil.rmtree`), bloqueando o checkout principal com saída `1`.
   - **`LLM10`:** limite estático `MAX_MANIFEST_BYTES = 262144` no `batch-plan`, `--limit` restrito em `gh-issues`, timeout positivo obrigatório e imposição de `max_executors_per_repo = 1` com serialização de *hotspots* (*single-writer*).
   - **`ASI02` / `ASI03`:** travas explícitas de aprovação humana antes de abertura de PR, deploy ou `terraform apply`, preservação integral de `scripts/harness/cli.py` ([ADR-0009](0009-lock-the-bootstrap-root.md)) e proibição de edição de `harness/baseline.json` por agente ([ADR-0014](0014-tamper-detection-baseline.md)).

4. **Paridade nos 3 alvos (`Antigravity`, `tools/export_claude.py` e `tools/export_openbot.py`):**
   - Sincronizar `plugin/plugin.json`, `docs/CATALOG.md` e `README.md` para `47` skills (`15` `standalone`).
   - Atualizar `tools/export_claude.py` e `tools/export_openbot.py` para exportar `plugin/scripts/ecosystem_ops.py` e as duas skills com suas referências, atualizar contagens para `47` skills, traduzir a orquestração multi-repositório para cada dialeto nativo (`.claude/agents/` + `spec_sync.py --transport claude` no Claude Code; `workflows/spec_dag_runner.py`, `openbot.start_task` e `pr_via_rest_api.py --request-approval` no OpenBot), reescrever caminhos relativos de `ecosystem_ops.py` em `.agents/skills/` no OpenBot para `/data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/ecosystem_ops.py` e garantir zero vazamentos entre plataformas.

5. **Governança de release `0.16.0` (`ADR-0049`, `ADR-0014`):**
   - Aplicar bump SemVer `MINOR` sincronizado `0.15.1 -> 0.16.0` em `CHANGELOG.md` (`## [0.16.0] - 2026-12-22`), `pyproject.toml`, `uv.lock`, `plugin/plugin.json`, `README.md`, `tools/_claude_templates.py`, `tools/export_openbot.py` e `scripts/harness/doctor.py` (`KIT_VERSION`), satisfazendo `check_changelog.py --check-version-sync --require-bump`.
   - Pausar após o bump de `scripts/harness/doctor.py` solicitando ao mantenedor humano executar `uv run python scripts/harness/check_tamper.py --update` para atualizar `harness/baseline.json`.

## Consequências

- Ecossistemas multi-repositório passam a contar com triagem e orquestração determinísticas em Lote 1 (`code`) e Lote 2 (`iac`) com *single-writer*, isolamento de credenciais GitHub e limpeza segura de worktrees, sem impactar repositórios individuais.
- Os três ambientes (`Antigravity`, `Claude Code` e `OpenBot`) mantêm paridade estrutural (`47` skills, `15` `standalone`, versão `0.16.0`) com zero vazamentos de dialeto.
- Até o mantenedor humano executar `uv run python scripts/harness/check_tamper.py --update`, `scripts/harness/check_tamper.py` apontará exclusivamente a alteração esperada de `KIT_VERSION` em `scripts/harness/doctor.py`.
