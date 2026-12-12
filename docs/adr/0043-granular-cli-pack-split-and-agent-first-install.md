# ADR-0043: CLI Granular, Fatoração em 13 Packs Coesos e Instalação Agent-First

- Date: 2026-12-12
- Status: Accepted

## Context

Após a purificação do Core Bundle (`6` `CORE_SKILLS`, regras core agnósticas de domínio) e a criação do manifesto `harness/catalog.toml` na `ADR-0042`, três lacunas ainda impediam a adoção granular em projetos reais:

1. `scripts/harness/init.py` projetava apenas `--packs` inteiros: não aceitava `--profile 1|2|3`, `--skills`, `--exclude-skills` nem `--sync-config`, e reexecutar `init --force` sem `--packs` perdia os packs e skills previamente declarados em `harness.toml`.
2. Seis packs ainda acoplavam subdomínios distintos (`web-ui` embutia controles BFF OAuth, `terraform` incluía `azure-architect` e `entra-fabric-oidc`, `data-engineering` embutia contratos ODCS e `dataops-ci-cd` dentro de `pipeline-ci-cd`, `ai-engineering` incluía `create-specialist` e `research-guard` incluía `vault-graph-rag`).
3. Não havia comando determinístico de listagem/recomendação nem guia de onboarding em 1 prompt (`INSTALL_WITH_AGENT.md`), catálogo legível (`docs/CATALOG.md`) ou wrapper multi-dialeto na fonte canônica (`tools/install.py`).

## Decision

1. **Descoberta e recomendação determinística (`scripts/harness/catalog.py`):**
   - Criado módulo `stdlib-only` com `list` e `recommend --target <path>` (suportando `--json`), operando exclusivamente em leitura sobre estrutura de pastas e manifestos não-symlink limitados a `262144` bytes.
   - Exposto também via `init.py` (`cli.py init --catalog` e `cli.py init --recommend --target <path>`), mantendo `scripts/harness/cli.py` com `0` bytes alterados (`ADR-0009`).

2. **CLI granular e preservação de upgrade em `init.py` e `doctor.py`:**
   - `scripts/harness/init.py` passa a aceitar `--profile 1|2|3`, `--skills <csv>`, `--exclude-skills <csv>`, `--sync-config`, `--catalog`, `--recommend` e `--json`, resolvendo transitivamente `requires_skills` via `harness/catalog.toml`, bloqueando exclusão de skills `core`, `meta` ou requeridas por outra skill ativa e atualizando `harness/baseline.json`.
   - Em alvos com `harness.toml` existente, omitir `--profile`, `--packs` ou `--skills` preserva os valores declarados em `[project].profile`, `[packs].enabled` e `[skills].enabled`; `--sync-config` aplica atualização cirúrgica preservando comentários e demais seções após validação via `config.parse`.
   - `scripts/harness/doctor.py` (`KIT_VERSION = "0.5.0"`) passa a validar a presença das skills exigidas por `[project].profile` e `[skills].enabled` em `.agents/skills/` (ou `.claude/skills/` no pacote Claude).

3. **Fatoração para `13` packs coesos e `36` skills:**
   - Criados `harness/packs/web-bff/` (`rules/web-bff.md` com controles `__Host-`, `HttpOnly; Secure; SameSite=Lax`, CSRF e proibição de `localStorage`), `harness/packs/azure-cloud/` (`azure-architect`, `entra-fabric-oidc`) e `harness/packs/data-contracts/` (`data-contracts-odcs`, `schema-drift-gatekeeper`).
   - Refatorados `web-ui`, `terraform` (agnóstico de nuvem), `data-engineering`, `ai-engineering`, `research-guard` (`skills = []`) e `github`.
   - Extraída `plugin/skills/dataops-ci-cd/SKILL.md` (`regime = "standalone"`) de `pipeline-ci-cd` e universalizados `pipeline-ci-cd/SKILL.md` e `github-architect.md`, elevando `plugin/skills/` para `36` skills.

4. **Vitrine Agent-First, wrapper `tools/install.py` e paridade `0.5.0`:**
   - Publicados `INSTALL_WITH_AGENT.md` e `docs/CATALOG.md` sincronizados com `harness/catalog.toml`.
   - Criado `tools/install.py` (`stdlib-only`) exclusivamente na fonte canônica (`ADR-0017`, `ADR-0027`), aceitando `--dialect <antigravity|claude|openbot> --target <repo>` e repassando flags de seleção para `init.py` (direto para `antigravity`, ou via árvore temporária exportada por `tools/export_claude.py` / `tools/export_openbot.py` para `claude` e `openbot`).
   - Versão `0.5.0` sincronizada em `pyproject.toml`, `plugin/plugin.json`, `scripts/harness/doctor.py`, `tools/_claude_templates.py`, `tools/export_openbot.py`, `README.md` e `CHANGELOG.md`.

## Consequences

- Repositórios consumidores recebem exatamente os controles, packs e skills necessários ao seu perfil e stack, mantendo `scripts/harness/cli.py`, `harness/core.toml` e `.agents/hooks.json` inalterados e o runtime projetado mono-dialeto.
- A validação de `tests/harness/test_readme_sync.py`, `tests/harness/test_version_sync.py`, `tests/harness/test_install_tool.py`, `tests/harness/test_export_claude.py` e `tests/harness/test_export_openbot.py` garante sincronismo contínuo entre catálogo, documentação, manifestos `0.5.0` e espelhos Claude/OpenBot.
- Como `scripts/harness/{config,init,doctor}.py` integram o baseline protegido por SHA-256, o humano deve atualizar `harness/baseline.json` via `uv run python scripts/harness/check_tamper.py --update` ao fechar a entrega (`ADR-0014`).
