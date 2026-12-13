# ADR-0044: Escopo `[determinism]` em `harness.toml` e Condição de Contorno `__session` no Pack `web-bff`

- Status: Accepted
- Date: 2026-12-12

## Contexto

1. Monorepos Python/Web que organizam testes de backend fora da pasta raiz (por exemplo em subpastas de API) ficavam com o gate `py-determinism` de `harness/packs/python/pack.toml` marcado como `SKIPPED` devido a `requires_glob = "tests/**/*.py"`, além de `scripts/harness/config.py` não permitir uma seção `[determinism]` em `harness.toml` para declarar `include` e `exempt_paths` (como já ocorre em `[comments]`, `[untrusted]` e `[code_risks]`).
2. Aplicações Backend-for-Frontend (BFF) expostas atrás de rewrites da CDN do Firebase Hosting sofrem remoção automática na borda de qualquer cookie diferente de `__session`. A exigência exclusiva do prefixo `__Host-` em `harness/packs/web-bff/rules/web-bff.md` gerava conflito normativo ao habilitar o pack `web-bff` nesses projetos.

## Decisão

1. Adicionar `"determinism"` a `TOP_LEVEL_KEYS` e `HarnessConfig.determinism` (`ScanSettings`) em `scripts/harness/config.py`, documentar `[determinism]` em `harness/templates/harness.toml`, alterar `requires_glob` do gate `py-determinism` para `"**/test_*.py"` em `harness/packs/python/pack.toml` e ensinar `harness/packs/python/scripts/check_test_determinism.py` (`stdlib-only`) a ler `include` e `exempt_paths` de `harness.toml` (mantendo fallback `tests/` quando `include` estiver vazio).
2. Documentar o isolamento de suítes containerizadas (`integration_db`) e E2E (`e2e/`) fora do `verify.py` padrão em `plugin/rules/testing.md`, detalhando `pytest-asyncio >= 1.0` (`asyncio_default_fixture_loop_scope = "session"`, `asyncio_default_test_loop_scope = "session"`) e sincronização por `asyncio.Event` em `harness/packs/python/rules/python.md` e `plugin/skills/write-tests/SKILL.md`.
3. Preservar `__Host-` como padrão primário em `harness/packs/web-bff/rules/web-bff.md` e `plugin/skills/auth-bff-oauth/SKILL.md`, adicionando a condição de contorno explícita para rewrites do Firebase Hosting: nome exato `__session` com semântica estrita *host-only* (sem `Domain`, `Path=/`, `HttpOnly; Secure; SameSite=Lax`), `Cache-Control: private, no-store` nas respostas `/api/**` e validação fail-closed de `X-Forwarded-Host` contra `ALLOWED_PUBLIC_HOSTS` e `PUBLIC_ORIGIN`.
4. Incrementar a versão sincronizada do kit e dos exportadores para `0.5.1` (`scripts/harness/doctor.py`, `pyproject.toml`, `plugin/plugin.json`, `tools/_claude_templates.py`, `tools/export_openbot.py`, `README.md` e `CHANGELOG.md`).

## Consequências

- Positivas: monorepos executam `py-determinism` nativamente dentro de `scripts/harness/verify.py`; projetos BFF sob Firebase Hosting podem ativar o pack `web-bff` sem falso positivo de auditoria; `doctor.py` distingue claramente instalações `0.5.1` das anteriores.
- Custos/Limites: a atualização de `harness/baseline.json` exige execução humana de `python scripts/harness/check_tamper.py --update` antes do Gate 4.
