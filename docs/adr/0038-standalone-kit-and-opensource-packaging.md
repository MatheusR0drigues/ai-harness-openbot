# ADR-0038: Kit Local Standalone, Packs Declarativos e Empacotamento Open Source (v0.4.0)

- Date: 2026-12-01
- Status: Accepted (evolui o modelo híbrido da `ADR-0012` preservando as camadas da `ADR-0016` e a raiz protegida da `ADR-0009`).

## Context

O modelo híbrido introduzido na `ADR-0012` dividia o `ai-harness` entre um Plugin Global copiado manualmente para diretórios do usuário (`~/.gemini/config/plugins/` ou `~/.claude/`) e um Kit Local projetado via `scripts/harness/init.py` nos repositórios de projeto. Na prática, essa separação gerava três atritos para adoção aberta e trabalho em equipe:

1. Repositórios compartilhados precisavam que cada pessoa ou ambiente de CI mantivesse o Plugin Global instalado e sincronizado fora do repositório.
2. Os packs em `harness/packs/` projetavam apenas regras e gates, sem conseguir entregar de forma declarativa skills e subagentes especialistas ligados à respectiva stack.
3. Os manifestos e documentos públicos ainda carregavam descrição pessoal e versão `0.3.0` sem `CONTRIBUTING.md`, `SECURITY.md` e `CHANGELOG.md`.

## Decision

1. **Kit local 100% standalone como modo único (`scripts/harness/init.py`):**
   - Eliminar o modo `hybrid` e qualquer leitura ou escrita em diretórios globais durante `init`.
   - `scripts/harness/cli.py` permanece intocado, preservando a raiz de recuperação protegida (`ADR-0009`).
   - `init.py` passa a projetar o **Core Bundle** (`kit-owned=True`): `4` regras (`security.md`, `ai-security.md`, `behavior.md`, `testing.md`), `5` subagentes (`researcher`, `planner`, `implementer`, `code-reviewer`, `security-auditor`) e `10` skills de workflow (`spec-fast-track`, `spec-driven`, `review`, `fix-bug`, `write-tests`, `verify-app`, `harness-setup`, `git-worktree-flow`, `repo-map`, `pr-impact-analysis`).
   - A arquitetura em três camadas da `ADR-0016` é preservada integralmente dentro do repositório consumidor: Camada Quente (`AGENTS.md` + `always_on` + regras do projeto), Camada Morna (`model_decision`/`glob` + regras de packs + skills) e Camada Fria (subagentes + `docs/adr/` + `specs/`).
   - `harness/templates/AGENTS.md` passa a ser autossuficiente e `--force` continua atualizando apenas `kit-owned`, preservando `project-owned`.

2. **Packs declarativos com `skills` e `agents` (`scripts/harness/config.py`, `harness/packs/`):**
   - `PACK_META_KEYS` passa a aceitar `skills` e `agents` opcionais em `pack.toml`, validados por formato (`^[a-z0-9]+(?:-[a-z0-9]+)*$`) e deduplicados preservando ordem.
   - A existência em `plugin/skills/` e `plugin/agents/` é exigida quando `plugin/plugin.json` está presente (repositório canônico e origem de `init.py`), permitindo que repositórios consumidores pós-`init` (sem `plugin/`) carreguem `load_pack` normalmente.
   - `init.plan` deduplica arquivos idênticos quando packs distintos compartilham uma mesma skill (como `pipeline-ci-cd` ou `dataviz-accessibility-darkmode`) e recusa symlinks ou caminhos que escapem da origem ou do destino.
   - Adição dos packs `ai-engineering` (`claude-architect`, `mcp-governance`, `secure-rag-design`, `create-specialist`) e `github` (`github-architect`, `pipeline-ci-cd`), além da integração declarativa do pack `terraform` (`azure-architect`, `terraform-iac`, `entra-fabric-oidc`), elevando `SUPPORTED_PACKS` para 9 packs.

3. **Integridade estrutural e diagnóstico (`scripts/harness/check_structure.py`, `scripts/harness/doctor.py`):**
   - `local_agent_collisions` em `check_structure.py` passa a reconhecer `CORE_AGENT_NAMES` e `pack.agents` dos packs habilitados em `harness.toml` como agentes `kit-owned` válidos, mantendo bloqueio incondicional para `RESERVED_AGENT_NAMES` e erro para colisões não declaradas em `[agents].allow_override`.
   - `doctor.py` define `KIT_VERSION = "0.4.0"` e adiciona `check_version`, `check_core_bundle` e verificação de `skills`/`agents` dos packs habilitados em `check_packs`.

4. **Paridade na transpilação Claude (`tools/export_claude.py`, `tools/_claude_templates.py`):**
   - O espelho `ai-harness-claude` transpila o modo standalone completo para `.claude/{rules,agents,skills,settings.json}`, adaptando `init.py`, `check_structure.py`, `doctor.py`, `harness-setup/SKILL.md` e `resources/adocao.md`, garantindo execução isolada sem `~/.claude/`.

5. **Empacotamento open source e versionamento sincronizado `0.4.0`:**
   - Remoção de `ata-para-cartoes` de `plugin/skills/` e higienização de termos pessoais em manifestos e documentação pública.
   - Bump sincronizado para `0.4.0` em `pyproject.toml`, `plugin/plugin.json`, `ROOT_PLUGIN_JSON`, `PLUGIN_MANIFEST_JSON` e `doctor.KIT_VERSION`, verificado em `tests/harness/test_version_sync.py`.
   - Criação de `CONTRIBUTING.md`, `SECURITY.md` e `CHANGELOG.md` no repositório canônico e no export `ai-harness-claude`.

## Consequences

- Repositórios consumidores passam a ser autônomos e reproduzíveis após `cli.py init`, sem depender de estado global fora do Git.
- A composição declarativa de packs mantém projetos enxutos (apenas o Core Bundle + stack habilitada), evitando copiar o catálogo completo de `plugin/` para todo repositório.
- O número de arquivos `kit-owned` por repositório aumenta em relação ao modo híbrido anterior, exigindo que atualizações do kit continuem passando por `cli.py init --force`.
- Conforme `ADR-0014`, após a conclusão das mudanças em `scripts/harness/`, o mantenedor humano deve regenerar `harness/baseline.json` com `python scripts/harness/check_tamper.py --update`.
- Distribuição empacotada via `uvx`/`pipx` e marketplace permanecem explicitamente fora de escopo para uma etapa futura (Fase 2).
