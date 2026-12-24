# ADR-0065: Otimização de Desempenho do Harness, Remoção de Hooks `no-op` e Isolamento de Concorrência

- Date: 2026-12-23
- Status: Accepted (refina [ADR-0009](0009-lock-the-bootstrap-root.md), complementa [ADR-0014](0014-tamper-detection-baseline.md), [ADR-0022](0022-hooks-file-kit-ownership.md), [ADR-0023](0023-scanner-candidate-listing.md), [ADR-0040](0040-stop-hook-worktree-scope-and-nested-git-pruning.md) e [ADR-0050](0050-stop-hook-fully-idle-gate.md))

## Contexto

Medições empíricas no ambiente de referência Windows 11 (`.venv` aquecida, após exclusões de antivírus) identificaram gargalos significativos de latência, criação repetida de subprocessos Python e contenção concorrente no runtime e na suíte de testes do `ai-harness`:

- **`verify.py --fast` (10 gates):** `19,36 s` por execução devido à execução estritamente serial, despacho via `uv run` com recompilação forçada (`PYTHONDONTWRITEBYTECODE=1`) e coleta redundante da árvore Git em cada sensor.
- **Hooks de ciclo de vida:** `hook post-invocation` (`261 ms`) e `hook post` (`296 ms`) pagavam custo completo de inicialização Python e importação ansiosa de `guards`/`check_secrets`/`check_untrusted`; além disso, `PreInvocation` e `PostInvocation` eram `no-op` literais (`{}`) instalados no kit Antigravity, somando ~`520 ms` por turno sem controle adicional.
- **Suíte de testes e exportadores:** `tests/harness/test_export_openbot.py` excedia `185 s` por execuções duplicadas e ausência de segmentação `@pytest.mark.integration`, enquanto `test_issue_39_privileged_config_claude.py` e `test_issue_41_subagent_routing_explore.py` somavam `13,34 s` com dezenas de subprocessos CLI repetitivos e teardown lento de arquivos `.git` read-only no Windows.
- **Concorrência multi-agente (`/swarm`) em `STATE_DIR`:** o fallback `recover_integrity_snapshot` em `scripts/harness/cli.py` varria `integrity-*.json` globalmente, permitindo que um journal expirado ou corrompido de outro repositório ou outra sessão bloqueasse uma recuperação legítima, e `hook.py:fast_verify` não serializava execuções concorrentes de `verify --fast` na mesma worktree.

## Decisão

1. **Remoção de `PreInvocation` e `PostInvocation` do kit Antigravity mantendo compatibilidade para terceiros:**
   - Remover os grupos `harness-pre-invocation` (`PreInvocation`) e `harness-post-invocation` (`PostInvocation`) de `.agents/hooks.json`, `harness/templates/hooks.antigravity.json`, `dialect.TEMPLATE_GROUPS` e `dialect.RENDERED_EVENTS` (`scripts/harness/dialect.py`).
   - Manter `"PreInvocation"` e `"PostInvocation"` explicitamente em `dialect.KNOWN_EVENTS` (e `handle_invocation` em `scripts/harness/hook.py`) para que configurações de terceiros que os utilizem continuem válidas em `check_structure.py`.
   - Preservar `"matcher": ""` em `PreToolUse` e `PostToolUse` para garantir cobertura integral das guardas (inclusive ferramentas MCP) e limpeza do journal transacional de integridade em `PostToolUse` mesmo quando a IDE omite `toolCall` no payload.

2. **Refinamento pontual do [ADR-0009](0009-lock-the-bootstrap-root.md) em `scripts/harness/cli.py` (`_Executor: humano_`):**
   - Alterar `recover_integrity_snapshot` (aplicação exclusiva pelo humano fora de sessão de agente, preservando `cli.py` bloqueado para edição por agentes) para listar apenas `integrity-{_repo_hash(root)}-*.json`, isolando repositórios distintos em `STATE_DIR`.
   - Separar journals bem-formados (`version == 1`, `root` correspondente, `_validated_files` íntegro) porém expirados (`> 30 s`) de outras sessões: quando houver exatamente `1` candidato válido recente, ignorar e limpar os journals expirados; quando não houver candidato válido recente, quando houver múltiplos candidatos válidos ambíguos (sem `session_id` único correspondente) ou quando existir qualquer JSON corrompido/adulterado no prefixo do repositório, manter a recusa estritamente *fail-closed*.

3. **Paralelização determinística, cache `stdlib`, inventário compartilhado e lockfile por worktree:**
   - `scripts/harness/verify.py`: executar gates elegíveis em paralelo via `ThreadPoolExecutor` (`--jobs N` / `HARNESS_VERIFY_JOBS`, padrão `min(4, os.cpu_count() or 1)`), preservando ordem determinística de relatório e falha mais cedo; despachar executáveis locais presentes em `.venv` diretamente com fallback para `_fallback_uv_command`; herdar `PYTHONDONTWRITEBYTECODE` do ambiente sem forçá-lo; gerar `1` inventário compartilhado único `AI_HARNESS_FILE_INVENTORY` (removendo qualquer valor herdado antes da injeção e apagando o temporário em `finally:`) consumido pelos sensores (`check_secrets.py`, `plugin/scripts/check_secrets.py`, `check_untrusted.py`, `check_code_risks.py`), mantendo execução standalone segura e paridade byte a byte ([ADR-0023](0023-scanner-candidate-listing.md)).
   - `scripts/harness/hook.py` e `scripts/harness/guards.py`: aplicar importação preguiçosa de `guards` em `hook.py` (com PEP 562 `__getattr__`), fast-path zero-git e resolução preguiçosa memoizada de `resolve_stop_root` preservando a precedência de `handle_stop` ([ADR-0040](0040-stop-hook-worktree-scope-and-nested-git-pruning.md), [ADR-0050](0050-stop-hook-fully-idle-gate.md)), cache de configuração por `(mtime_ns, size)` em `guards._safe_secret_settings` e lockfile atômico por worktree `STATE_DIR/verify-<repo_sha16>.lock` (`O_CREAT | O_EXCL`, TTL `300 s`, detecção de PID vivo cross-platform, timeout `60 s` *fail-closed* e teto `max_workers=min(2, os.cpu_count() or 1)`) em `hook.py:fast_verify`.

4. **Governança da baseline de integridade ([ADR-0014](0014-tamper-detection-baseline.md)):**
   - Após a aplicação humana das edições privilegiadas em `scripts/harness/cli.py` e `.agents/hooks.json`, a atualização de `harness/baseline.json` é executada exclusivamente pelo humano via `uv run python scripts/harness/check_tamper.py --update`.

## Consequências

- **Desempenho e previsibilidade:** redução drástica da latência de `verify.py --fast`, eliminação do overhead `no-op` em todo turno do Antigravity, redução do custo de `hook post` e isolamento seguro de rajadas concorrentes em `/swarm`.
- **Segurança:** todas as `10` `required_guards` e os `6` `required_gates` permanecem ativos e independentes; `AI_HARNESS_FILE_INVENTORY` valida versão `v1`, `resolved_root`, arquivo regular (não symlink), tamanho máximo e contenção de diretórios anti-traversal; `verify-<repo_sha16>.lock` previne corridas e falha fechado em timeout; a recuperação em `cli.py` preserva integralmente os casos *fail-closed*.
- **Compatibilidade e rollback:** nenhum contrato externo de hook de terceiros quebra (`KNOWN_EVENTS` e `handle_invocation` preservados). Em caso de regressão, a reversão ocorre via `git revert` das alterações e nova execução humana de `uv run python scripts/harness/check_tamper.py --update`.
