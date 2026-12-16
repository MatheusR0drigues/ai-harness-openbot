# ADR-0050: Gate Fail-Safe `fullyIdle` no Hook `Stop`

- Status: Accepted
- Date: 2026-12-16

## Contexto

Quando o agente entra em pausa aguardando uma *background task* (`run_command` assíncrono) ou um subagente ativo, o Google Antigravity dispara o evento `Stop` com `fullyIdle: false`. Sem distinguir essa pausa transitória de um encerramento real de turno, `scripts/harness/hook.py:handle_stop` executava `verify --fast` no meio de trabalho concorrente (colidindo com processos/subagentes ainda em execução ou gerando `{"decision": "continue"}` indevido) e interferia no despertar reativo do runtime. Além disso, comandos longos sem `NotificationTimeoutSeconds` (especialmente no Windows/PowerShell) podem deixar o agente aguardando indefinidamente se uma *background task* travar.

## Decisão

1. **Normalização fail-safe em `scripts/harness/payload.py`:** adicionar `fully_idle: bool = True` em `Event` e extrair `fully_idle = data.get("fullyIdle") is not False` em `payload.parse()`. Apenas o booleano estrito `false` no payload desativa `fully_idle`; campo ausente, `true` ou qualquer outro valor (`None`, `0`, `""`, `"false"`, `[]`) mantém `fully_idle=True` para impedir bypass acidental do `verify --fast`.
2. **Precedência e preservação de estado em `scripts/harness/hook.py:handle_stop`:** aplicar a ordem `tamper_fn -> TERMINAL_REASONS -> not event.fully_idle -> session_mutated -> has_changes_fn -> verify_fn`. Quando `not event.fully_idle`, `handle_stop` retorna `{"decision": "stop"}` imediatamente, sem chamar `has_changes_fn` nem `verify_fn`, e **preserva** `mutated-<sid>.flag` e `stop-<sid>.count` intactos para que o `Stop` final (`fullyIdle: true` ou ausente) continue validando mutações pendentes e respeitando `MAX_CONTINUATIONS`.
3. **Paridade na exportação Claude Code (`tools/export_claude.py`):** atualizar os patches de `_adapt_payload_py` e `_adapt_hook_py` para propagar `fully_idle = data.get("fullyIdle") is not False`, retornar `Response(0)` vazio em `not event.fully_idle` preservando `mutated-<sid>.flag` e `stop-<sid>.count`, e condicionar o reset do contador a `if event.continuation_active is False and event.fully_idle:`.
4. **Diretriz operacional e documentação:** recomendar `NotificationTimeoutSeconds` em `run_command` potencialmente longos em `plugin/rules/behavior.md`, documentar `fullyIdle` na tabela do evento `Stop` em `docs/agent-setup.md` e manter a atualização de `harness/baseline.json` sob responsabilidade do mantenedor humano via `check_tamper.py --update` (ADR-0014).

## Consequências

- Pausas para aguardar *background tasks* ou subagentes não disparam `verify --fast` prematuramente e não perdem o rastreamento de mutações nem o limite de tentativas automáticas do `Stop` final.
- Como `fully_idle` só é falso para `fullyIdle === false`, payloads sem o campo (como CLI/IDE legados e Claude Code) permanecem protegidos pelo comportamento padrão.
- As alterações em `scripts/harness/payload.py` e `scripts/harness/hook.py` exigem refresh explícito de `harness/baseline.json` pelo mantenedor humano antes do fechamento do Gate 4.
