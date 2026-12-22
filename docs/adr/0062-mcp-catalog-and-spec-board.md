# ADR-0062: Catálogo Declarativo MCP, Núcleo `spec-state.v1` Cross-Repo e Pacote Companheiro `spec-board-mcp` (`v0.4.0`)

- Status: Accepted
- Date: 2026-12-22

## Contexto

O `ai-harness` consolidou a recomendação de perfis, packs e skills (`harness/catalog.toml`), o protocolo cross-repo com nós humanos `- _Executor: humano_`, digests `jcs-sha256-v1` e `--risk-tier` *fail-closed* ([ADR-0058](0058-cross-repo-spec-and-human-dag.md)), a orquestração multi-repositório ([ADR-0059](0059-ecosystem-audit-and-delivery-workflow.md)), a aposentadoria dos especialistas globais ([ADR-0060](0060-retire-global-specialist-agents.md)) e o layout consolidado `<alvo>/.harness/` ([ADR-0061](0061-harness-dotdir-layout.md)). Restavam duas lacunas integradas:

1. **Governança declarativa opt-in de servidores MCP:** oferecer inventário curado, recomendação por pack com pré-checagem de Tríade Letal (`MCP10`), gate estático rápido e auditoria passiva offline em `doctor.py` compatível tanto com a fonte canônica (`harness/`) quanto com o layout consumidor (`.harness/`), sem violar a proibição `MCP09` de escrita autônoma em arquivos de configuração MCP.
2. **Projeção estruturada `spec-state.v1` e painel acompanhante `spec-board-mcp` (`v0.4.0`):** emitir estado determinístico das especificações via `validate_spec.py --json` (incluindo `executor`, `waitingHuman`, `riskTier`, `crossRepo`, `handoffOrigin`/`peerSpec` e `sync` offline) e servi-lo em um servidor MCP `stdio` isolado com interface single-file `v0.4.0` acessível (Carbon Neutro Dark/Light, Okabe-Ito WCAG 2.2 AA, 22 ícones Duotone SVG, DAG SVG interativo `swimlanes`/`compact` e 4 abas) fora do plugin core e do runtime Python `stdlib-only`.

## Decisão

Adotam-se decisões arquiteturais integradas cobrindo as duas specs da entrega `v0.19.0` (`specs/mcp-catalog-and-spec-board-core/` e `specs/spec-board-ui-v04-and-xrepo-support/`), preservando `scripts/harness/cli.py` ([ADR-0009](0009-lock-the-bootstrap-root.md)), `harness/core.toml` e o runtime Python `stdlib-only`:

1. **Catálogo MCP declarativo e `Layout` unificado (`harness/mcp-catalog.toml` -> `.harness/mcp-catalog.toml`):**
   - Manter `harness/mcp-catalog.toml` (`schema_version = 1`, 11 servidores curados *First-Party First* com fallback governado `context7`) separado de `harness/catalog.toml`, rejeitando `@latest`, `:latest`, `npx -y`, `uvx` sem trava, `http://` sem TLS e qualquer `mcp_config.json` dentro de `plugin/`.
   - Estender `config.Layout` com `mcp_catalog_rel` (`harness/mcp-catalog.toml` em `SOURCE_LAYOUT` e `.harness/mcp-catalog.toml` em `DOTDIR_LAYOUT`); `scripts/harness/mcp_catalog.py` (`stdlib-only`), `config.py`, `init.py` (incluindo allowlist de migração legada), `check_structure.py` (`check_mcp_catalog`) e `doctor.py` (`check_mcp_configs`, `--include-user-mcp`) resolvem o caminho dinamicamente via `Layout`.
   - `cli.py init --recommend [--json]` exibe `recommended_mcps`, `snippets` por cliente e `trifecta_audit` em modo estritamente somente leitura, sem jamais criar ou editar configurações MCP do usuário (`MCP09`).
   - `doctor.py` preserva a âncora canônica `import check_structure / import config / import verify` para `tools/export_openbot.py` (`import mcp_catalog  # isort: skip` após `import verify`).

2. **Contrato `spec-state.v1` aditivo e reconciliado com `cross-repo-spec-and-human-dag` (`validate_spec.py --json`):**
   - Manter `scripts/harness/validate_spec.py` e `plugin/scripts/validate_spec.py` byte-idênticos, `stdlib-only` e neutros em plataforma, preservando 100% do modo texto e dos subcomandos `--seal-lock`, `--emit-handoff`, `--risk-tier` e `--*-ecosystem-index`.
   - Em `--json` (`schemaVersion = 1`), emitir campos aditivos com defaults single-repo (`tasks[].executor`, `waitingHuman`, `riskTier`, `crossRepo`, `progress.coreState.{handoffOrigin, peerSpec}` e `sync` offline), delegando `build_risk_tier_state` diretamente ao `evaluate_risk_tier` canônico *fail-closed* (`P1`–`P5`, `TIER_1_HOTL` vs. `TIER_2_HITL`, Gate `4` nunca colapsado) sem duplicação de lógica.
   - Atualizar `plugin/skills/spec-driven/resources/progress.md` (`<= 45` linhas com `Handoff Origem`, `Spec Par` e dupla trava em `## Gates`), `plugin/agents/implementer.md` (marcação `[-]`/`[x]`) e `plugin/skills/spec-driven/SKILL.md` (chamada estritamente opcional de `open_spec_board`).

3. **Pacote companheiro isolado `packages/spec-board-mcp/` e arquitetura modular de UI `v0.4.0`:**
   - Isolar o servidor MCP `stdio` somente leitura em `packages/spec-board-mcp/` (Node.js/TypeScript ESM com dependências exatas sem `^`/`~`, zero novas dependências adicionadas para a UI `v0.4.0`, excluído em `tools/export_claude.py` e `tools/export_openbot.py`, validado pelo gate `spec-board-mcp` em `harness.toml`).
   - Executar `validate_spec.py --json` exclusivamente via `execFile` (`shell: false`, timeout `<= 10s`, `PYTHONUTF8=1`) após allowlist estrita de `feature` contra path traversal e symlink escape (`CWE-22`/`CWE-59`/`CWE-78`).
   - Estruturar o frontend `v0.4.0` em 5 módulos (`src/ui/{styles.css,icons.ts,dag.ts,shell.ts,app.ts}`) empacotados via `scripts/build.mjs` em `dist/app.html` single-file (`< 10 MiB`) com escape de `</style>` e `</script>` sob CSP *default-deny* (`default-src 'none'`, sem `unsafe-eval`, `z.config({ jitless: true })`), zero globals em `icons.ts`/`dag.ts`/`shell.ts` (testáveis via `FakeDom`), 100% `createElement`/`createElementNS`/`textContent` (zero `innerHTML`/`localStorage` obrigatório/`ui/resource-teardown`).
   - Preservar dupla trava (`!validatorPassed || gate.sensor !== "pass"`) nos botões `approve-gate` por linha (`D1`), usar `updateModelContext` no Estado A sem chamadas `sendMessage` (`D2`), exibir `HOTL (auto)` nos Gates `1`–`3` colapsados mantendo sobrescrita humana e Gate `4` obrigatório (`D3`), manter UI modular em 5 arquivos sem globals (`D4`), estender `spec-state.v1` de forma aditiva com delegação única a `evaluate_risk_tier` (`D5`), escapar `</style>`/`</script>` em `build.mjs` e preservar âncora OpenBot em `doctor.py` (`D6`), e adotar reconciliação pós-merge + governança de baseline em 2 etapas (`D7`).

4. **Governança de release `v0.19.0` e baseline de integridade:**
   - Atualizar `plugin/skills/mcp-governance/SKILL.md` (controles 1P HTTPS, TOFU SHA-256, 5 indicadores `MCP03`, DLP pré-chamada, invocação `stdio` segura no Windows e orçamento de contexto) e `plugin/skills/harness-setup/SKILL.md`.
   - Sincronizar `0.19.0` nos manifestos e exportadores mantendo `49` skills, `5` subagentes globais e refresh de `harness/baseline.json` estritamente sob execução humana (`uv run python scripts/harness/check_tamper.py --update`, [ADR-0014](0014-tamper-detection-baseline.md)).

### Matriz de Controles OWASP

| ID | Vetor endereçado | Controle aplicado |
| :--- | :--- | :--- |
| `MCP01` | Credenciais hardcoded em configs MCP ou catálogo | Gate estático e `doctor.py` falham sem ecoar o valor do segredo |
| `MCP02` | Servidores mutáveis sem modo somente leitura | Flags/headers RO obrigatórios no catálogo e checados pelo `doctor.py` |
| `MCP03` | Envenenamento de ferramentas e *rug pull* remoto | Allowlist HTTPS, TLS 1.2+, TOFU SHA-256, 5 indicadores e DLP em `mcp-governance` |
| `MCP04` | Versões flutuantes (`@latest`, `npx -y`) e `http://` | Bloqueio em `check_mcp_catalog`, `doctor.py` e pins exatos em `package.json` |
| `MCP09` | Shadow MCP e escrita autônoma em configs MCP | Proibição de `mcp_config.json` em `plugin/`, `init` somente leitura e aviso no `doctor.py` |
| `MCP10` | Tríade Letal e superexposição de ferramentas | `trifecta_audit` em `--recommend`/`doctor.py` e orçamento `<= 2` MCPs / `<= 2` `eager_tools` |
| `LLM01` / `LLM02` | Injeção indireta em Markdown/JSON e EchoLeak | `textContent`/`createElementNS` exclusivos, CSP `default-src 'none'` e zero `url()`/`@import` em CSS |
| `LLM05` | Saída/payload não confiável e breakout `<style>`/`<script>` | Validação Zod `jitless: true`, escape em `build.mjs` e zero `innerHTML`/`eval`/`new Function` |
| `LLM10` | DoS local por polling ou arquivos gigantes | `pollInFlight`, pausa em `visibilityState`, `snapshotSignature`, limites `64 KiB`/`256 KiB`/`10 MiB` e timeout `<= 10s` |
| `ASI02` / `ASI03` | Aprovação com gate vermelho e adulteração de controles | Dupla trava `sendMessage`, Estado A sem `sendMessage`, Gate `4` `HITL` obrigatório; `cli.py`, `core.toml` e `baseline.json` protegidos |
| `CWE-22` / `CWE-59` | Path traversal e symlink escape em `spec.meta.json`/`.spec-lock.json`/`handoff-*.md` | Checagem `is_symlink()` e confinamento `resolve()` antes da leitura em `validate_spec.py` e `validate.ts` |

## Consequências

- Recomendação, validação estática e auditoria passiva de MCPs operam de forma determinística, offline e compatível com ambos os layouts (`harness/` e `.harness/`) sem violar `MCP09`.
- `validate_spec.py --json` e `packages/spec-board-mcp/` compartilham fonte única de verdade com `cross-repo-spec-and-human-dag` (`evaluate_risk_tier`, `estimate_tokens`, `EXECUTOR_REF`/`EXECUTOR_MAP`), entregando uma UI `v0.4.0` acessível e auditável sem adicionar dependências ao plugin ou ao runtime Python.
- Alterações em `scripts/harness/*.py` permanecem acusadas por `check_tamper.py` até revisão humana e execução manual de `uv run python scripts/harness/check_tamper.py --update`.
