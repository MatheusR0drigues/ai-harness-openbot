# ADR-0063: Reescrita Estrita de Markdown `.harness/`, Endurecimento de `check_structure.py` e Correções `K-01`/`K-02`/`K-03` (`v0.19.1`)

- Date: 2026-12-22
- Status: Accepted (complementa [ADR-0061](0061-harness-dotdir-layout.md) e [ADR-0062](0062-mcp-catalog-and-spec-board.md))

## Contexto

Após a adoção do layout consolidado `.harness/` (`v0.18.0`, ADR-0061) e a release `v0.19.0` (`b169529`, ADR-0062), o diagnóstico nos três repositórios consumidores Claude Code (`databricks-etl` PR #384, `projetos-power-bi` PR #64 e `terraform-dados-infra` PR #7) evidenciou três defeitos (`K-01`, `K-02`, `K-03`) e uma tolerância excessiva no sensor de estrutura:

1. **`K-01` (caminhos legados em `.md` instalados):** `scripts/harness/init.py` reescrevia caminhos `.harness/` apenas em `core.toml`, `pack.toml` e `PROJECT_TEMPLATES`, copiando regras, agentes e skills crus — deixando `scripts/harness/`, `harness/packs/`, `harness/core.toml`, `harness/baseline.json`, `harness/mcp-catalog.toml`, `harness.toml` e (no dialeto Claude) referências planas `.claude/rules/{product,tech,structure,anti-patterns}.md` em vez de `.claude/rules/project/...`. Além disso, `plugin/rules/CLAUDE.md` citava apenas `scripts/harness/verify.py`.
2. **Sensor `check_structure.py` mascarando drift:** `_dotdir_equivalent_exists` permitia que arquivos `.md` `kit-owned` de consumidores `.harness/` continuassem citando `scripts/harness/` e `harness/` desde que o equivalente em `.harness/` existisse.
3. **`K-02` (`anti-patterns.md` no dialeto Claude):** na migração plana `.claude/rules/anti-patterns.md` -> `.claude/rules/project/anti-patterns.md`, `tools/export_claude.py` copiava o arquivo byte a byte, deixando o filtro `paths:` apontando para o caminho removido (enquanto repositórios com filtro próprio como `projetos-power-bi` — `reports/**`, `scripts/**`, `tests/**` — devem preservá-lo integralmente).
4. **`K-03` (`pbip-sanity-baseline.json`):** `init.py` não migrava `harness/pbip-sanity-baseline.json`, enquanto `check_pbip_sanity.py` passou a procurar apenas `.harness/pbip-sanity-baseline.json` quando `.harness/` existia.

## Decisão

1. **D1 — Quatro mapeamentos em `_rewrite_consumer_markdown` (`scripts/harness/init.py` e `tools/export_claude.py`):**
   - Aplicar reescrita exclusivamente em arquivos `.md` projetados para o consumidor (`kit_files`, `pack_files`, `extra_skill_files`), com lookbehind `(?<![.\w/:])`, decodificação `utf-8-sig` estrita (`InitError` em byte inválido) e idempotência garantida (sem `..harness/` nem `.harness/.harness/`):
     1. `scripts/harness/` -> `.harness/runtime/` (exceto `scripts/harness/cli.py init`, pois `init.py` e `catalog.py` são omitidos de `.harness/runtime/`).
     2. `harness.toml` -> `.harness/config.toml` (preservando linhas que já contrastam com `.harness/config.toml` e linhas legadas de `adocao.md`).
     3. `harness/packs/` -> `.harness/packs/` e `harness/{core.toml,baseline.json,catalog.toml,mcp-catalog.toml,pbip-sanity-baseline.json}` -> `.harness/...` (preservando `<ai-harness>/...`, `../`, `origin/main:...` e `| I-03 |`/`| I-10 |` em `adocao.md`).
     4. Dialeto Claude (`tools/export_claude.py`): `.claude/rules/{product,tech,structure,anti-patterns}.md` (formas individuais, agrupadas `{...}` e placeholders `<camada|escopo|nome>`) -> `.claude/rules/project/...` e `.claude/rules/{security,ai-security,behavior,testing}.md` -> `.claude/rules/core/...`, preservando `<ai-harness>/...`, `uv run` e linhas `M-06` / `"antigo"` em `adocao.md`.
   - Atualizar `plugin/rules/CLAUDE.md` (`transform_agents_md`, `is_plugin_rule=True`) para reconhecer ambos os layouts: `.harness/runtime/verify.py` (consumidores) e `scripts/harness/verify.py` (fonte canônica).

2. **D2 — Endurecimento do sensor `scripts/harness/check_structure.py`:**
   - Remover `_dotdir_equivalent_exists` e sua chamada em `check_references`, de modo que consumidores `.harness/` reprovem (`exit 1`) qualquer arquivo `.md` `kit-owned` que cite caminhos legados como `scripts/harness/verify.py` ou `harness/core.toml`, mantendo a fonte canônica válida.
   - Corrigir dois falsos positivos revelados pela varredura `K-01` de todos os `15` packs e `49` skills: ignorar `"..." in raw` em `_local_markdown_refs` (exemplo EchoLeak `` `![](http...)` `` em `cross-repo-handoff/SKILL.md:34`) e aceitar a menção documental `.agents/mcp_config.json` em `relax_kit` (paridade com `.claude/mcp_config.json` já aceito nos exportadores).

3. **D3 — `K-02` (`anti-patterns.md` — Opção A aprovada):**
   - Na migração flat -> project do dialeto Claude, `_rewrite_legacy_anti_patterns_filter` analisa apenas o frontmatter YAML inicial (`stdlib-only`) e reescreve o caminho **somente** quando `paths:` possuir exatamente `1` entrada normalizada igual a `.claude/rules/anti-patterns.md` (preservando aspas, prefixo `./`, indentação, EOL e 100% do corpo `AP-NNN`).
   - Filtros customizados (ex.: `reports/**`, `scripts/**`, `tests/**` em `projetos-power-bi`), listas com `2+` entradas e arquivos sem frontmatter/`paths:` são copiados byte a byte.
   - Se `.claude/rules/project/anti-patterns.md` já existir no destino (pós-`v0.18.0`) com o filtro legado padrão único, `init` preserva o arquivo `project-owned` byte a byte e emite apenas `WARNING:` em `_migration_warnings`.

4. **D4 — `K-03` (`pbip-sanity-baseline.json`):**
   - `scripts/harness/init.py` migra `harness/pbip-sanity-baseline.json` -> `.harness/pbip-sanity-baseline.json` byte a byte (independentemente de `--packs`), com validação symlink/`_is_within`, guarda em `apply()` exigindo o destino em disco antes do `unlink`, e limpeza via `os.rmdir("harness")`. Se ambos existirem com bytes divergentes, mantém ambos inalterados (mesmo com `--force`) e emite `WARNING:`; se idênticos, remove apenas o legado.
   - `harness/packs/bi-pbip/scripts/check_pbip_sanity.py` adiciona `_resolve_read_baseline_path`: em layout `.harness/` sem `--baseline`, usa `harness/pbip-sanity-baseline.json` como fallback somente leitura dentro de `root_resolved` com aviso `[pbip-sanity][warning]` em `stderr` (*fail-closed* em JSON inválido). `--write-baseline` grava exclusivamente em `.harness/pbip-sanity-baseline.json`; se ambos existirem em leitura, `.harness/` tem precedência com aviso.

5. **D5 — Governança humana:**
   - `scripts/harness/cli.py` permanece intocado ([ADR-0009](0009-lock-the-bootstrap-root.md)).
   - `harness/baseline.json` é atualizado exclusivamente pelo humano via `uv run python scripts/harness/check_tamper.py --update` ([ADR-0014](0014-tamper-detection-baseline.md)), cobrindo `scripts/harness/init.py`, `scripts/harness/check_structure.py` e `scripts/harness/doctor.py`.

## Consequências

- **Benefícios:** regras, agentes e skills instalados refletem com exatidão o layout `.harness/` (e `.claude/rules/{core,project}/` no Claude Code), regressões voltam a ser barradas por `check_structure.py`, filtros customizados de `anti-patterns.md` são preservados sem mutação silenciosa e `pbip-sanity-baseline.json` deixa de se perder na migração.
- **Compatibilidade e rollback:** a fonte canônica não sofre reescrita nos seus `.md`; o fallback de leitura PBIP garante continuidade mesmo antes da reexecução de `init --force`. Eventual reversão é feita por `git revert` do commit da `v0.19.1` e refresh humano de `harness/baseline.json`.
