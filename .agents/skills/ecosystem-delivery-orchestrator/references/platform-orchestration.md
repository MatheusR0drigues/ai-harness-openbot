# Orquestração por Plataforma e Contrato de Paralelismo

Define como coordenar múltiplos repositórios em worktrees dedicadas mantendo **no máximo `1` executor ativo por repositório** e **serialização *single-writer* em *hotspots***.

## 1. Invariantes Universais de Execução

- **Isolamento por worktree:** cada lote ativo (`code` ou `iac`) de um repositório executa em sua própria worktree dedicada (`../wt-<repo-slug>-<batch-slug>-code` ou `-iac`).
- **Um executor por repositório (`max_executors_per_repo = 1`):** nunca dispare dois executores concorrentes no mesmo repositório; se houver múltiplas candidatas no mesmo repositório, execute sequencialmente na ordem emitida por `/data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/ecosystem_ops.py batch-plan`.
- **Hotspots serializados:** qualquer arquivo listado em `hotspots[]` deve concluir a tarefa no Lote 1 (`code`) antes de iniciar a tarefa que o referencia no Lote 2 (`iac`) ou na candidata seguinte.

## 2. Modo A — Threads Isoladas (`openbot.start_task`, 1 Gerente por Repositório)

Recomendado para entregas com contratos cross-repo (`cross-repo-handoff`) e preservação de contexto isolado:

1. **Sincronização de estado (`spec_sync.py`):** coordene produtor e consumidores com `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py init|update|dispatch|watch|parity|record-pr --transport openbot`, emitindo payloads estruturados `openbot.start_task`.
2. **Modo hookless e CI gate:** confirme que `.github/workflows/harness-verify.yml` e `verify.py` estão íntegros em cada worktree (`1` tópico editando código por repositório por vez, sem hooks locais bloqueantes).
3. **Abertura coordenada de PRs:** cada thread abre apenas o PR do próprio repositório após passar `verify.py`, revisão independente e aprovação humana explícita via `pr_via_rest_api.py --request-approval`.

## 3. Modo B — Execução DAG Multi-Worktree (`workflows/spec_dag_runner.py`)

Recomendado quando o coordenador despacha lotes independentes em múltiplos repositórios sem acoplamento de contrato em tempo real:

1. **Despacho via `workflows/spec_dag_runner.py` e `openbot.start_task`:** o coordenador lê o plano JSON de `batch-plan`, agrupa por onda topológica sem violar `cross_repo_deps` e despacha via `workflows/spec_dag_runner.py` / `openbot.start_task` respeitando no máximo `1` executor por repositório em worktree dedicada.
2. **Consolidação de evidências:** cada executor reporta apenas `arquivo:linha`, saída real de `verify.py` e `git diff --stat`, sem despejar arquivos inteiros no contexto do coordenador.
3. **Limitação de escopo:** executores nunca abrem PR nem aplicam `terraform apply` autonomamente; todas as mutações externas aguardam o Gate Humano 2 no coordenador.

## 4. Revisão Independente e Trava de Aprovação de PR

- **Contexto novo obrigatório:** quem implementou o código ou a configuração IaC nunca aprova a própria mudança. Acione `code-reviewer` e `security-auditor` em contexto limpo após `verify.py` retornar código `0`.
- **Trava explícita de PR (`pr_via_rest_api.py --request-approval`):** nenhum PR é aberto sem confirmação explícita do humano no Gate Humano 2 listando repositório, branch, resumo de impacto e saídas dos gates.
