# ADR-0049: Trava Determinística de Paridade e Bump de Versão em Releases

- Status: Accepted
- Date: 2026-12-15

## Contexto

Embora o repositório possua `tests/harness/test_version_sync.py` e o gate `changelog-sanity` introduzido na ADR-0048, nenhum sensor verificava automaticamente que branches/PRs com novas entregas (`feat`, `fix` em superfície de produto, novos packs/skills/agentes ou novas notas em `CHANGELOG.md`) realmente incrementaram a versão SemVer em relação à branch base antes do merge, nem que `CHANGELOG.md` permanecia sincronizado com os manifestos durante todo o ciclo de desenvolvimento.

## Decisão

1. Estender `harness/packs/release-craft/scripts/check_changelog.py` (`stdlib-only`) com duas flags opcionais:
   - `--check-version-sync`: valida que a primeira seção SemVer de `CHANGELOG.md` (abaixo de `## [Unreleased]`, quando houver) coincide com todos os manifestos de versão presentes (`pyproject.toml`, `package.json`, `plugin/plugin.json`, `*-plugin/plugin.json`, `scripts/harness/doctor.py`, `README.md` e templates de exportação), impondo limite de leitura de `1048576` bytes.
   - `--require-bump`: compara o histórico e o diff desde `merge_base(base_ref, HEAD)` (respeitando `GITHUB_BASE_REF` ou `origin/main`/`main`/`origin/master`/`master` e aceitando `git_runner` injetável para testes determinísticos sem `git` real), exigindo `MINOR` para commits `feat`/`!` ou adições em `harness/packs/`, `plugin/skills/` e `plugin/agents/`, e `PATCH` para edições de `CHANGELOG.md` ou `fix` em superfície de produto, mantendo commits puramente `docs`/`chore`/`test` e repositórios não-Git (`ai-harness-claude` / `ai-harness-openbot` exportados em `tmp_path`) livres de bloqueio.
2. Registrar `changelog-version-sync` (`fast = true`) e `release-version-bump` (`fast = false`) em `harness.toml`, expandir `harness/packs/release-craft/pack.toml` com `changelog-sanity` (`--check-version-sync`) e `version-bump` (`--check-version-sync --require-bump`), e configurar `fetch-depth: 0` em `.github/workflows/ci.yml`.
3. Atualizar sincronizadamente o `ai-harness` para a versão `0.7.0` (`scripts/harness/doctor.py` exige atualização de `harness/baseline.json` pelo mantenedor humano via `check_tamper.py --update`, conforme ADR-0014).

## Consequências

- PRs e merges com novas entregas ou patch notes falham deterministicamente em `verify.py` e no CI caso a versão ou o `CHANGELOG.md` fiquem defasados.
- Repositórios exportados sem histórico `.git` e commits puramente documentais ou de manutenção interna não sofrem falsos positivos.
