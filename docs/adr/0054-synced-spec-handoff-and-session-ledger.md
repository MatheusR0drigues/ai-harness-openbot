# ADR-0054: Synced Spec Handoff e Sync Ledger Local Fora do Git

- Status: Accepted
- Date: 2026-12-20

## Contexto

Nos fluxos `spec-driven` (continuação de especificações longas em ondas `same-repo`) e `cross-repo-handoff` (entregas produtor-consumidor entre repositórios independentes com sidecars `.sha256`), a transição entre sessões de agentes dependia de coordenação manual de contexto, verificação manual de digests em disco e abertura descoordenada de Pull Requests sem vínculo mútuo. Além disso, abordagens baseadas em polling por LLM ou gravação de estado em arquivos versionados poluem o histórico Git, geram consumo desnecessário de tokens (LLM10) e aumentam o risco de vazamento de caminhos locais ou segredos.

## Decisão

1. **Sync Ledger JSON local fora do Git (`plugin/scripts/spec_sync.py`):**
   - Implementar o utilitário CLI `stdlib-only` (`plugin/scripts/spec_sync.py`, Python `>= 3.11`) mantendo o estado sincronizado exclusivamente fora de qualquer repositório Git (`~/.ai-harness/sync/<correlation-id>.json`, sobrescrevível por `--state-dir` ou `AI_HARNESS_SYNC_DIR`), com `schema_version = 1`, limite de `65536` bytes, gravação atômica via arquivo temporário + `os.replace` em UTF-8 LF e permissões POSIX `0700`/`0600`.
   - Rejeitar padrões de segredos antes da gravação sem ecoar o valor sensível em `stderr` (LLM02), validar caminhos contra path traversal/symlinks e sanitizar qualquer texto renderizado em `stdout` removendo controles ASCII/bidi Unicode, neutralizando marcações zero-click (`![...](http...)`, `<iframe`, `<script`) e delimitando dados do Ledger em blocos `[UNTRUSTED-LEDGER-DATA]` (LLM01/ASI01/LLM05).
2. **Watcher zero-token e fallback de closeout:**
   - O subcomando `spec_sync.py watch` realiza sondagem local apenas em disco com `0` chamadas de rede ou a provedores de LLM (`--timeout` entre `1` e `7200` segundos, `--poll-interval >= 0.05`, saída `0` no match, `2` no timeout, `1` em `FAILED`/`ABORTED` ou corrupção).
   - No Google Antigravity, o watcher em background opera em compatibilidade com `fullyIdle: false` do hook `Stop` ([ADR-0050](0050-stop-hook-fully-idle-gate.md)) e `NotificationTimeoutSeconds` explícito; `spec_sync.py resume-hint` fornece retomada determinística por plataforma caso a Sessão A encerre ou o timeout expire.
3. **Política loopback anti-SSRF e resolução determinística de `projectId` (`dispatch`):**
   - A resolução de `projectId` no transporte Antigravity segue estritamente 3 níveis: `--project-id`, `~/.ai-harness/projects.json` (`--projects-file` / `AI_HARNESS_PROJECTS_FILE`) e `product.v1.ConversationService/ListConversations`.
   - O cliente HTTP Connect (`ListConversations` e `CreateConversation`) impõe política loopback anti-SSRF estrita: esquema `http`/`https`, proibição de credenciais embutidas (`user:pass@`), allowlist exclusiva de hosts `{"127.0.0.1", "localhost", "::1"}`, bloqueio imediato de redirecionamentos `3xx` (`_NoRedirectHandler`), TLS verificado (`ssl.create_default_context()`), timeout `<= 10` segundos e payload mínimo sem código-fonte ou segredos, além de suporte a `--dry-run`.
4. **Fechamento coordenado de Pull Requests com cross-reference mútua:**
   - O subcomando `spec_sync.py parity` valida criptograficamente em disco os digests SHA-256 normalizados em LF contra os sidecars `.sha256` e o Sync Ledger em `cross-repo` (ou continuidade de onda e existência de `progress.md`/`tasks.md` em `same-repo`), além de exigir `verify_passed`, `review_verdict == "PASS"`, branch não principal, `commit_sha`, `remote_pushed` e `behind_base_commits == 0`.
   - `spec_sync.py pr-links` exige `PARITY VALID` como pré-condição obrigatória para emitir links de PRs irmãos; cada sessão atua estritamente em `1` repositório com confirmação humana explícita (`pr_confirmation` ou `--request-approval` no OpenBot), e `spec_sync.py record-pr` registra `pr_number`, `pr_url` e `head_sha`, sinalizando `cross_ref_pending: true` no 1º PR até confirmação via `--cross-ref-synced`.
5. **Enriquecimento sem alterar `44` skills e paridade estrutural nos exportadores:**
   - O protocolo integra-se cirurgicamente em `plugin/skills/spec-driven/SKILL.md`, `plugin/skills/spec-driven/resources/progress.md`, `plugin/skills/cross-repo-handoff/SKILL.md` e `plugin/skills/git-worktree-flow/SKILL.md`, mantendo exatamente `44` skills e `CORE_SKILL_NAMES` inalterados.
   - `tools/export_claude.py` e `tools/export_openbot.py` adaptam `plugin/scripts/spec_sync.py` deterministicamente via `_must_replace` no bloco delimitado `# === PLATFORM_TRANSPORT_BEGIN/END ===`, traduzem a prosa das skills para `claude --resume` e `openbot.start_task` / `--request-approval`, excluem `tests/harness/test_spec_sync_antigravity.py` via `FORBIDDEN_FILES` e falham em qualquer vazamento case-insensitive de `antigravity`, `antigravity_`, `conversationservice` ou `.gemini`.
6. **Governança, controles intactos e release `0.12.0`:**
   - Mantém `scripts/harness/cli.py` intocado ([ADR-0009](0009-lock-the-bootstrap-root.md)), `pr_confirmation` intacta em `scripts/harness/guards.py` e zero configuração MCP (`mcp_config.json`) no plugin.
   - Executa bump sincronizado para `0.12.0` ([ADR-0049](0049-release-version-bump-gate.md)), permanecendo o refresh de `harness/baseline.json` por `scripts/harness/check_tamper.py --update` sob execução manual exclusiva do mantenedor humano após revisão do diff de `scripts/harness/doctor.py` ([ADR-0014](0014-tamper-detection-baseline.md)).

## Consequências

- Entregas `cross-repo` e ondas `same-repo` ganham correlação determinística fora do Git, espera sem gasto de tokens, checagem criptográfica em disco antes de abrir PRs e cross-reference mútua auditável.
- Os três dialetos suportados (Antigravity, Claude Code e OpenBot) compartilham o mesmo núcleo determinístico e suíte portável (`tests/harness/test_spec_sync.py`) sem vazamento de termos de plataforma.
- Até que o mantenedor humano execute `uv run python scripts/harness/check_tamper.py --update`, `scripts/harness/check_tamper.py` reportará exclusivamente a alteração esperada de `KIT_VERSION` em `scripts/harness/doctor.py`.
