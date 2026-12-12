# ADR-0042: Núcleo Modular do Core Bundle e Manifesto `harness/catalog.toml`

- Date: 2026-12-11
- Status: Accepted

## Context

Com a expansão de packs e skills do `ai-harness`, o Core Bundle projetado por padrão em todo repositório acumulava diretrizes específicas de domínio (cookies `__Host-`, DLQs, filtros salvos de BI, invariantes de quarentena em pipelines de dados, `StructType`/`assertDataFrameEqual`) nas 4 regras universais e incluía 10 skills em `CORE_SKILLS`, mesmo em repositórios simples (Perfil 1). Além disso, `harness/packs/chatbot-agents/rules/chatbot-agents.md` estava marcado com `trigger: always_on`, carregando seu conteúdo em sessões fora do escopo de agentes conversacionais.

Era necessário purificar o núcleo universal para reduzir ruído de contexto (*Context Rot*), manter a aderência estrita ao runtime `stdlib-only` e introduzir um catálogo único e declarativo capaz de governar perfis, packs e regimes de skills sem acoplar metadados nos frontmatters YAML das skills nem modificar a raiz de recuperação `scripts/harness/cli.py`.

## Decision

- **Purificação de domínio das 4 regras core e ajuste da regra `chatbot-agents`:**
  - `plugin/rules/{security,ai-security,behavior,testing}.md` passam a conter apenas invariantes agnósticos de domínio/stack.
  - Os controles específicos removidos foram consolidados nos seus domínios naturais: `harness/packs/web-ui/rules/ui_ux_design.md`, `harness/packs/data-engineering/rules/data-engineering.md` e `plugin/skills/review/SKILL.md`.
  - `harness/packs/chatbot-agents/rules/chatbot-agents.md` passa a usar `trigger: model_decision` (Camada Morna / *Scoped Recall*), carregando apenas quando o contexto envolver chatbots agênticos.
- **Redução de `CORE_SKILLS` de `10` para `6` skills universais:**
  - `CORE_SKILLS` em `scripts/harness/init.py` e `scripts/harness/doctor.py` passa a incluir exclusivamente `spec-fast-track`, `spec-driven`, `review`, `fix-bug`, `write-tests` e `git-worktree-flow`.
  - `verify-app`, `harness-setup`, `repo-map` e `pr-impact-analysis` deixam o Core Bundle mínimo e permanecem descritas por regime no catálogo (`profile` / `standalone`).
  - `scripts/harness/cli.py` e `harness/core.toml` permanecem intocados, respeitando a `ADR-0009` e a `ADR-0011`.
- **Manifesto declarativo `harness/catalog.toml`, schema em `config.py` e fitness function `check_catalog`:**
  - Criado `harness/catalog.toml` (parseado com `tomllib`, `stdlib-only`) como fonte única de verdade para os 3 perfis (`1..3`), os 10 packs e as 35 skills (regimes `core`, `profile`, `constellation`, `standalone` e `meta`), com projeção `kit-owned` em `init.py` quando presente na fonte.
  - `scripts/harness/config.py` passa a expor `Catalog`, `ProfileEntry`, `SkillEntry`, `CatalogPackEntry` e `load_catalog`, rejeitando chaves desconhecidas, regimes inválidos e `min_profile` fora de `1..3`, além de aceitar os campos opcionais `[project].profile` e `[skills].enabled` em `harness.toml`.
  - `scripts/harness/check_structure.py` adiciona `check_catalog` para garantir integridade referencial do catálogo (detecção de skills órfãs em `plugin/skills/`, referências inexistentes em `profiles`/`requires_skills`/`composes_with`, divergência entre `regime = "core"` e `CORE_SKILL_NAMES`, e ciclos em `requires_skills`).
- **Sincronização dos exportadores e documentação:**
  - `tools/export_claude.py` (incluindo `tools/_claude_templates.py`) e `tools/export_openbot.py` passam a incluir `harness/catalog.toml`, refletir as `6` skills em `CLAUDE_CORE_SKILLS` e adaptar a validação da regra `chatbot-agents.md` sem frontmatter `model_decision` no espelho Claude.
  - `plugin/skills/harness-setup/SKILL.md` e `README.md` foram atualizados para documentar o Core Bundle de `6` skills e o papel de `harness/catalog.toml`.

## Consequences

- Repositórios inicializados com o kit local recebem um núcleo enxuto de `4` regras, `5` subagentes e `6` skills universais mais `harness/catalog.toml`, reduzindo tokens carregados por sessão e isolando diretrizes de domínio nos respectivos packs.
- Qualquer adição, remoção ou mudança de regime de skill passa a ser verificada deterministicamente pelo gate `structure` (`check_catalog`), evitando órfãs ou ciclos de dependência.
- Como `scripts/harness/{config,init,doctor,check_structure}.py` integram o conjunto protegido por hash SHA-256, `check_controls.py` acusará divergência intencional até que o humano regenere `harness/baseline.json` via `python scripts/harness/check_tamper.py --update` conforme `ADR-0014`.
