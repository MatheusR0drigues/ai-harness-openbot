# ADR-0046: Endurecimento de Guardas, Escopo do `Stop` Hook e Resiliência em Worktrees (Auditoria Empírica #26–#35)

Status: Accepted  
Date: 2026-12-15

## Contexto

Uma auditoria empírica sobre 77 sessões reais (460 transcripts de coordenadores e subagentes) executadas no Google Antigravity ao longo de 10 dias evidenciou dez classes de atrito recorrente no `ai-harness` v0.6.0, concentradas em falsos positivos de guardas, escopo excessivo do `Stop` hook e suposições frágeis em *git worktrees* limpas no Windows:

1. **Deadlock `subagent_routing` vs `/swarm` (#26):** `guards.py` exigia o token `flash` em `swarm add`, mas a ferramenta nativa `swarm` aceita apenas IDs completos (`gemini-4-hydrogen-*`, `gemini-4-neon-*`, `claude-sonnet-5-5-*`).
2. **`Stop` hook cego ao contexto (#27):** 160 bloqueios em subagentes somente leitura (`planner`, `code-reviewer`, `security-auditor`), sessões sem edição e turnos intermediários antes de mutação.
3. **`cli.py init` em worktrees nativas (#28):** `init.py` recusava qualquer diretório sob `~/.gemini/`, bloqueando checkouts gerenciados em `~/.gemini/antigravity/worktrees/<repo>/<slug>`.
4. **`secret_in_write` em ferramentas não-gravadoras e mocks (#29):** disparos de `generic-secret-assignment` em `send_message`, `post_message`, `exit_plan_mode`, metadados UI e valores sintéticos explícitos (`mock-*`, `test-*`).
5. **`privileged_config` em leitura e baseline (#30):** bloqueio de scripts oficiais do plugin sob `~/.gemini/config/plugins/`, cmdlets PowerShell read-only (`Get-ChildItem`), `python -c` sem escrita e `git add`/`checkout` de `harness/baseline.json`.
6. **Falsos positivos de parser shell e rede local (#31):** `Invalid IPv6 URL` em `exfil_url`, interpolações `$($_.Prop)` em `_inline_subshells`, `Test-Path .env` / `git status .env*` em `sensitive_file` e `data_egress` em loopback (`127.0.0.1` / `localhost`).
7. **Pack `terraform` (#32):** bloqueio de `gh pr create --body @"..."@` (here-string PowerShell), `-Exclude *.tfstate*`, `Test-Path` / `git check-ignore` e `terraform state list`.
8. **Resiliência de gates em worktrees e Windows (#33):** `__pycache__/*.pyc` sujando `git status`, falha de `uv run` sob sandbox (`FileNotFoundError`/`PermissionError`), mensagens pouco acionáveis sem `.terraform/` ou `node_modules/` e `py-determinism` ignorando `api/tests/` em monorepos.
9. **Fluxo `git_workflow` pós-merge (#34):** bloqueio de `git pull --ff-only origin main` e ausência de alerta offline sobre worktrees defasadas em relação ao `origin/main` local.
10. **DX do plugin e contratos de subagentes (#35):** `suggestedPrompts` truncado de 6 para 3 no `plugin.json`, `.tmp.driveupload` em `check_untrusted.py`, caminhos relativos em `read_file`, `"parent"` em `send_message` e uso de `rg` ausente no Windows.

## Decisão

1. **Roteamento `/swarm` (`scripts/harness/guards.py`):** aceitar explicitamente modelos leves/médios reais do `swarm` (`hydrogen` até `high`, `neon`/`sonnet` `low`/`medium`, `haiku` e `flash`/`flash_lite`) mantendo bloqueio para vazio, `inherit`, `opus`, `pro`, `carbon`, `orchestrator`, `argon` e `xhigh`.
2. **Escopo por sessão no `Stop` hook (`scripts/harness/hook.py`):** registrar marcadores `active-<session>.flag` e `mutated-<session>.flag` em `STATE_DIR` durante `SessionStart`/`PreToolUse`; quando a sessão rastreada não realizou escritas nem comandos shell potencialmente mutantes, encerrar imediatamente sem rodar `fast_verify`, e limitar `HARNESS CONFIG INVALID` a 1 tentativa automática.
3. **Worktrees nativas do Antigravity (`scripts/harness/init.py`):** permitir `--target` sob `~/.gemini/antigravity/worktrees/` apenas quando houver marcador `.git`, mantendo `~/.gemini/config/` e demais pastas internas estritamente bloqueadas; exibir orientação clara para `--force` no `--dry-run` com conflito.
4. **Precisão em `secret_in_write` (`payload.py`, `guards.py`, `check_secrets.py`, `plugin/scripts/check_secrets.py`):** ignorar ferramentas puras de UI em `payload.py`, exigir apenas regras de alta confiança em `send_message`/`post_message`/`exit_plan_mode`, e aceitar mocks sintéticos explícitos (`mock|dummy|fake|synthetic|test` + `-` ou `_`) exclusivamente nas regras genéricas de atribuição.
5. **Distinção read-only vs mutação (`guards.py`, `terraform_guard.py`):** liberar scripts sob `~/.gemini/config/plugins/`, cmdlets read-only (`Get-ChildItem`, `Test-Path`, `Get-Item`), `python -c` sem verbos de mutação, `git add`/`checkout`/`restore` de `harness/baseline.json` (mantendo escritas diretas bloqueadas), here-strings PowerShell, `terraform state list`, checagens de metadados (`git status`/`check-ignore`/`ls-files`, `Test-Path`) e requisições HTTP loopback sem upload de arquivo nem pipe.
6. **Resiliência de gates e sincronização Git (`verify.py`, `check_test_determinism.py`, `hook.py`, `git-worktree-flow`):** desabilitar geração de bytecode (`PYTHONDONTWRITEBYTECODE=1`), implementar fallback de `uv run` em `FileNotFoundError`/`PermissionError`, emitir diagnóstico acionável para `.terraform/` e `node_modules/` ausentes, auto-descobrir pastas `**/tests` em monorepos, permitir `git pull --ff-only` em `main`/`master` e emitir aviso offline no `SessionStart` quando a branch de feature estiver atrás de `origin/main`.
7. **Higiene do plugin (`plugin/` e `check_untrusted.py`):** limitar `suggestedPrompts` a 3 itens, ignorar `.tmp.driveupload` em `check_untrusted.py` e endurecer instruções de `Recipient`, caminhos absolutos, TDD no mesmo turno e busca no Windows nos 5 subagentes core e skills `spec-driven`/`spec-fast-track`.

## Consequências

- **Zero regressão de controles:** todos os guardas obrigatórios de `harness/core.toml`, o bloqueio a `cli.py` ([ADR-0009](0009-lock-the-bootstrap-root.md)), a proteção contra segredos reais, egresso externo e escrita/commit/merge/push em `main`/`master` ([ADR-0039](0039-optional-worktree.md)) permanecem íntegros.
- **Baseline de integridade atualizado:** `harness/baseline.json` é regenerado para refletir os hashes SHA-256 exatos de `scripts/harness/*.py` integrados.
- **Compatibilidade de versão:** a versão `0.6.0` permanece sincronizada nos manifestos até o próximo corte de release.
