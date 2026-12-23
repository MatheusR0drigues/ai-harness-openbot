# ADR-0064: Mensagem Clara para Bloqueio de Acesso/Modificação em `privileged_config`

- Date: 2026-12-23
- Status: Accepted (complementa [ADR-0014](0014-tamper-detection-baseline.md))

## Contexto

Na guarda `privileged_config` (`scripts/harness/guards.py`, função `_privileged_shell_reason`), comandos Python inline que passam argumentos extras via `sys.argv` para ler arquivos privilegiados (como `.mcp.json`) são bloqueados por segurança porque `not extra_args` é exigido na heurística de leitura segura.

Porém, a mensagem de bloqueio dizia:

```text
shell modification targeting privileged {category} configuration (`{tok}`) requires the human directly (see `docs/adr/`).
```

Isso induzia o usuário e o agente a acreditar que uma tentativa de **leitura** estava tentando **modificar** `.mcp.json`.

## Decisão

1. **Manter a política de bloqueio inalterada:** comandos Python inline com `extra_args` continuam sendo bloqueados quando referenciam arquivos privilegiados (nenhum enfraquecimento de controle).
2. **Corrigir a mensagem de erro:** alterar `shell modification targeting privileged` para `shell access/modification targeting privileged` em `_privileged_shell_reason`, deixando explícito que o bloqueio cobre tanto leitura/acesso quanto modificação.
3. **Cobrir com teste:** adicionar `test_inline_python_sys_argv_mcp_json_message_mentions_access` em `tests/harness/test_issue_30_privileged_config.py`.
4. **Governança da baseline:** `harness/baseline.json` é atualizado exclusivamente pelo humano via `uv run python scripts/harness/check_tamper.py --update` ([ADR-0014](0014-tamper-detection-baseline.md)).

## Consequências

- **Benefícios:** diagnóstico fiel quando a guarda bloqueia comandos de inspeção envolvendo `.mcp.json` ou outros arquivos privilegiados, sem ampliar a superfície permitida.
- **Compatibilidade e rollback:** nenhum contrato de hook muda; reversão por `git revert` e novo `check_tamper.py --update` pelo humano.
