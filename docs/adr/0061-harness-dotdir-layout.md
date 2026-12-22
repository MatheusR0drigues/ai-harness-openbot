# ADR-0061: Layout Consolidado `.harness/` em Repositórios Consumidores

- Date: 2026-12-22
- Status: Accepted

## Contexto

Ao projetar o kit local do `ai-harness` em repositórios consumidores por meio de `scripts/harness/init.py` e `tools/install.py`, o layout legado utilizava exatamente a mesma árvore da fonte canônica (`scripts/harness/`, `harness/`, `harness.toml` na raiz e `docs/adr/0000-template.md` inclusive no Perfil 1). Na prática e em evidência empírica de POC, esse acoplamento gerou quatro problemas concretos:

1. **Poluição da raiz do projeto consumidor:** repositórios enxutos passavam a exibir `scripts/`, `harness/` e `harness.toml` ao lado do código da aplicação, além de `docs/adr/` mesmo quando configurados no Perfil 1 (`essential`).
2. **Ruído em linters de projeto:** ferramentas como `ruff` escaneavam `scripts/harness/` (e depois `.harness/runtime/`) acusando 71 erros em `cli.py` devido à compatibilidade sintática mínima com Python 3.6 preservada antes da verificação de versão `>= 3.11`.
3. **Duplicação de `rules/` dentro dos packs:** cada pack copiado para o consumidor replicava `rules/*.md` tanto na pasta de regras do dialeto (`.agents/rules/` ou `.claude/rules/`) quanto dentro de `harness/packs/<pack>/rules/`.
4. **Falta de segregação estrutural no Claude Code:** todas as regras do consumidor ficavam planas em `.claude/rules/`, misturando regras `kit-owned` (`core` e `packs`) com regras `project-owned`, além de expor caminhos relativos frágeis em hooks de packs quando o diretório de trabalho mudava.

Ao mesmo tempo, a fonte canônica (`ai-harness`) e seus repositórios fonte exportados (`ai-harness-claude`, `ai-harness-openbot`) dependem do layout `scripts/harness/`, `harness/` e `harness.toml` em suas ferramentas de desenvolvimento, testes e fluxos de contribuição.

## Decisão

Adotar o layout consolidado sob `.harness/` exclusivamente em repositórios consumidores, mantendo o runtime único `stdlib-only` (Python `>= 3.11`) e preservando intacto o layout da fonte canônica:

1. **D1 — Fronteira exclusiva para consumidores (`.harness/` vs. fonte canônica):**
   - Repositórios consumidores passam a armazenar toda a infraestrutura do kit sob `.harness/`: `.harness/config.toml` (`project-owned`), `.harness/core.toml` (`kit-owned`), `.harness/baseline.json` (`kit-owned`), `.harness/catalog.toml` (`kit-owned` quando presente na fonte), `.harness/runtime/*.py` (`kit-owned`) e `.harness/packs/<pack>/` (`kit-owned`).
   - A fonte canônica `ai-harness` e os repositórios fonte exportados (`ai-harness-claude`, `ai-harness-openbot`) preservam integralmente `scripts/harness/`, `harness/`, `harness.toml` e `plugin/` (quando aplicável).

2. **D2 — Descritor `Layout` único e detecção dinâmica em `scripts/harness/config.py`:**
   - Centralizar `Layout` (`frozen=True, slots=True`), `SOURCE_LAYOUT` e `DOTDIR_LAYOUT`, além de `detect_layout()` e `resolve_config_path()`, em `scripts/harness/config.py`, evitando criar módulo adicional que ampliaria a superfície monitorada de `PROTECTED_MODULES` e `baseline.json`.
   - Corrigir a resolução de `config_root` quando o arquivo de configuração é `.harness/config.toml` (evitando caminhos duplicados `.harness/.harness/`) e manter compatibilidade com execução externa (`--repo-root`, `--config`, `harness_root` conforme [ADR-0028](0028-external-verify-and-config.md)).

3. **D3 — Enxugamento do runtime e remoção de `rules/` duplicado em packs de consumidores:**
   - Omitir `init.py` e `catalog.py` ao projetar `.harness/runtime/` no consumidor (mantendo ambos na fonte canônica).
   - Omitir o subdiretório `rules/` ao projetar `.harness/packs/<pack>/`, mantendo apenas `pack.toml` (com comandos reescritos e validados por `tomllib` + `config.parse`) e `scripts/`. Em `config.load_pack()`, exigir a existência física de `rules/` somente quando `plugin/plugin.json` estiver presente na raiz (fonte canônica), preservando a checagem contra path traversal em ambos os layouts.

4. **D4 — Criação condicional de `docs/adr/0000-template.md` por perfil:**
   - Omitir `docs/adr/0000-template.md` quando o perfil efetivo do consumidor for `1` (`essential`), criando-o apenas quando não existir e o perfil efetivo for `2` ou `3`.

5. **D5 — Migração atômica de consumidores legados por allowlist explícita e `os.rmdir`:**
   - Quando `init` detectar artefatos legados (`harness.toml` na raiz, `scripts/harness/`, `harness/`, `.claude/rules/*.md` planos ou comandos legados em hooks), planejar as ações `migrate` (cópia byte a byte de `harness.toml` para `.harness/config.toml` preservando comentários, nunca sobrescrevendo `.harness/config.toml` existente mesmo com `--force`) e `remove` (restrita a uma allowlist explícita `_LEGACY_KIT_ALLOWLIST` de arquivos `kit-owned`).
   - Aplicar sempre todas as escritas atômicas antes de qualquer `remove`, executando limpeza de diretórios vazios apenas com `os.rmdir` de baixo para cima (proibido `shutil.rmtree`) para nunca apagar arquivos `project-owned` em `scripts/` ou `harness/`.

6. **D6 — Paridade entre os três dialetos e proteção de guardas (`guards.py`):**
   - **Antigravity:** hooks em `.agents/hooks.json` com `python ../.harness/runtime/cli.py hook <evento> --agent antigravity` e `python ../.harness/packs/<pack>/scripts/<script>` sem aspas duplas ([ADR-0004](0004-antigravity-hooks-call-python-directly.md)).
   - **Claude Code:** regras organizadas em `.claude/rules/{core,packs,project}/` (com frontmatter `paths:` preservado e migração de regras planas legadas sem sobrescrever `project/`), e todos os hooks de runtime e packs ancorados em `${CLAUDE_PROJECT_DIR}/.harness/...` ([ADR-0033](0033-claude-hook-project-dir.md)), mantendo ambos os formatos legados reconhecidos em `LEGACY_KIT_COMMANDS`.
   - **OpenBot:** consumidor hookless com `.github/workflows/harness-verify.yml` executando `python .harness/runtime/check_tamper.py` e `python .harness/runtime/verify.py`, e paridade de projeção em `tools/install.py`.
   - **Guardas (`guards.py`):** proteger todos os caminhos `kit-owned` sob `.harness/` (`.harness/core.toml`, `.harness/baseline.json`, `.harness/runtime/**`, `.harness/packs/**`) e `.claude/rules/{core,packs}/**` contra escrita e comandos destrutivos de shell, mantendo proteção defensiva nos caminhos legados e preservando editáveis `.harness/config.toml` e `.claude/rules/project/**` (sujeitos a `secret_in_write`).

7. **D7 — Compatibilidade de packs e exclusão do `.harness` no `ruff`:**
   - Adicionar `--exclude .harness` aos comandos `ruff` (`py-format` e `py-lint`) em `harness/packs/python/pack.toml`.
   - Atualizar os scripts de packs (`audit_deps.py`, `check_test_determinism.py`, `verificar_comentarios.py`, `research_guard.py`, `check_spark_antipatterns.py`, `check_pbip_sanity.py`, `check_contract_hashes.py`) para resolver `.harness/config.toml` e `.harness/runtime` com fallback para o layout legado, incluindo `.harness/pbip-sanity-baseline.json` fora do filtro de dot-dirs.

8. **D8 — Governança humana obrigatória para `cli.py` e `harness/baseline.json`:**
   - Manter `scripts/harness/cli.py` protegido contra edição autônoma por agente ([ADR-0009](0009-lock-the-bootstrap-root.md)): a adaptação dinâmica de `RUNTIME_REL` e `PROTECTED_MODULES` (em sintaxe compatível com Python 3.6 antes de `check_version`) é aplicada manualmente pelo humano a partir do diff entregue pelo agente.
   - Manter `harness/baseline.json` sob regeneração explícita pelo humano via `uv run python scripts/harness/check_tamper.py --update` ([ADR-0014](0014-tamper-detection-baseline.md)) após revisão das alterações nos módulos protegidos.

## Consequências

- **Benefícios:** repositórios consumidores mantêm raiz limpa, não sofrem falsos positivos de `ruff` sobre o runtime do harness, migram do layout legado sem perda de comentários nem de hooks de terceiros e separam claramente regras `core`, `packs` e `project` no Claude Code.
- **Retrocompatibilidade:** o runtime único opera em ambos os layouts (`SOURCE_LAYOUT` e `DOTDIR_LAYOUT`) sem duplicação de código, permitindo que a fonte canônica e consumidores legados em transição continuem funcionando.
- **Ação humana requerida antes do fechamento da entrega:** enquanto o humano não aplicar o patch de `scripts/harness/cli.py` (`ADR-0009`) e não executar `uv run python scripts/harness/check_tamper.py --update` (`ADR-0014`), `check_tamper.py` apontará drift esperado na fonte canônica em relação a `harness/baseline.json`; após a execução humana, `uv run python scripts/harness/verify.py` deve encerrar com `ALL GATES PASSED`.
