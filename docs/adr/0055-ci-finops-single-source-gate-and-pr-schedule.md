# ADR-0055: Otimização FinOps de CI/CD com Gate Fonte Único e Concurrency em PR

- Date: 2026-12-21
- Status: Accepted

## Context

Nos últimos 30 dias (baseline medido), o repositório `ai-harness` consumiu ~568 min de GitHub Actions (~319 min nos primeiros 20 dias de Dez/2026), sendo o 2º maior consumidor da conta. A causa raiz era a execução redundante de `uv run python scripts/harness/verify.py` em três workflows paralelos a cada `push` em `main`:

- `ci.yml` (`142s`), além de duplicar a execução já realizada em `pull_request`;
- `sync-claude.yml` (`229s` de `Source gate` + `85s` de export/target gate/push);
- `sync-openbot.yml` (`152s` de `Source gate` + `45s` de export/target gate/push).

Somado ao arredondamento por minuto inteiro de cada job, cada `push` em `main` executava o gate fonte 3 vezes (~653s / ~10,9–11,6 min somados). Adicionalmente, `ci.yml` é exportado integralmente para os espelhos `ai-harness-claude` e `ai-harness-openbot`, portanto o gatilho `push` também gerava CI redundante nos espelhos após cada sync.

Esta decisão atualiza parcialmente o D5 de [ADR-0017](0017-claude-sync-exporter.md) e [ADR-0027](0027-openbot-hookless-ci-and-dag-workflows.md) apenas quanto ao gatilho e à topologia de execução do gate fonte, mantendo 100% dos controles de segurança e integridade de exportação.

## Decision

1. **Remover `push` de `ci.yml` e habilitar cache/cancelamento de PR:**
   - `.github/workflows/ci.yml` mantém `pull_request`, `workflow_dispatch` e `schedule` semanal em minuto quebrado (`17 6 * * 1`, segunda-feira 06:17 UTC / 03:17 BRT), sem gatilho `push` em `main`/`master`.
   - Adiciona `concurrency` com `group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}` e `cancel-in-progress: ${{ github.event_name == 'pull_request' }}`, cancelando apenas execuções obsoletas de PR.
   - Adiciona `enable-cache: true` no step `astral-sh/setup-uv` em todos os workflows.
   - Mantém `ci.yml` autocontido para exportação direta aos espelhos (`tools/export_claude.py` e `tools/export_openbot.py`).
2. **Orquestrar o gate fonte uma única vez via `.github/workflows/sync-mirrors.yml`:**
   - `sync-mirrors.yml` é o único entrypoint acionado por `push` em `main` e `workflow_dispatch`, com `permissions: contents: read` e `concurrency: { group: sync-mirrors-main, cancel-in-progress: false }`.
   - O job `source-gate` roda `uv run python scripts/harness/verify.py` uma única vez sem acesso a secrets.
   - Os jobs `sync-claude` e `sync-openbot` declaram `needs: source-gate` e invocam os reusable workflows locais `./.github/workflows/sync-claude.yml` e `./.github/workflows/sync-openbot.yml` em paralelo, passando explicitamente apenas o respectivo secret (`CLAUDE_SYNC_SSH_KEY` ou `OPENBOT_SYNC_SSH_KEY`), sem `secrets: inherit`.
3. **Converter `sync-claude.yml` e `sync-openbot.yml` em reusable workflows (`workflow_call`):**
   - Cada arquivo declara apenas seu próprio secret como `required: true`, remove o step duplicado `Source gate` e mantém intactos `permissions: contents: read`, `concurrency` própria com `cancel-in-progress: false`, pinning SHA-40 das actions externas, `persist-credentials: false`, zero `${{` em `run:`, exportação, `Exported target gate` e push SSH com fingerprint validado (`StrictHostKeyChecking=yes`, `IdentitiesOnly=yes`, sem `--force`/`--no-verify`).
4. **Atualizar contratos estáticos e regex de pinning:**
   - `tests/harness/test_workflows.py` passa a exigir exatamente `["ci.yml", "sync-claude.yml", "sync-mirrors.yml", "sync-openbot.yml"]` e aceita referências locais restritas a `./.github/workflows/[A-Za-z0-9_-]+\.ya?ml` além de Actions externas fixadas por SHA-40.
   - `tools/export_claude.py` e `tools/export_openbot.py` atualizam apenas a substituição exata da lista de workflows no teste exportado (que permanece `["ci.yml"]`).

### Alternativas descartadas

- **Unificar ambos os pushes em um único job:** misturaria `CLAUDE_SYNC_SSH_KEY` e `OPENBOT_SYNC_SSH_KEY` no mesmo runner/contexto, violando o isolamento estrito de segredos.
- **Encadear via `workflow_run`:** exigiria checkout explícito de SHA não confiável do gatilho, aumentaria risco e ainda deixaria `workflow_dispatch` individual sem cobertura limpa.

## Consequences

- Cada `push` em `main` passa a executar `verify.py` na fonte **1 vez** em vez de 3 (estimativa projetada: ~653s para ~272s por push, cerca de 55–58% menos segundos antes de ganhos de cache; redução real a confirmar após merge no GitHub Actions).
- Pushes obsoletos em PR são cancelados automaticamente, e os espelhos `ai-harness-claude` e `ai-harness-openbot` deixam de disparar `ci.yml` redundante ao receber commits já validados.
- O isolamento de segredos fica reforçado em nível de plataforma pelo contrato `workflow_call` com declaração explícita por repositório.
- O `schedule` semanal em minuto quebrado atua como rede de segurança para detectar deriva de ambiente ou dependências sem reintroduzir duplicação em `push`.
- Fica proibido usar `secrets: inherit`, adicionar `push` de volta em `ci.yml`, reintroduzir `Source gate` duplicado nos reusable workflows ou permitir `uses:` local fora de `./.github/workflows/<nome>.yml`.
- **Observação para follow-up (fora deste escopo):** em `tools/export_claude.py`, `_adapt_harness_toml` já converte `["uv", "run", "pytest"]` em `["python", "-m", "pytest"]`; portanto, o step `Exported target gate` executa `pytest` duas vezes em cada espelho (`verify.py` seguido de `python -m pytest`). Manter como follow-up explícito caso o contrato de ADR-0017/ADR-0027 seja revisado.
