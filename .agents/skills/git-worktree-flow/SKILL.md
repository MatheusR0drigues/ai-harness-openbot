---
name: git-worktree-flow
description: "Padroniza o ciclo Git em branch de feature, com worktree dedicada opcional (../wt-<repo>-<slug>), commits livres após tarefas com verify --fast verde, push livre em branch de feature e pedido explícito de permissão para abrir Pull Request ao fim da demanda."
---

# Fluxo Git com Branch de Feature, Worktree Opcional e Permissão de PR (`git-worktree-flow`)

Define o ciclo padrão para qualquer alteração de código ou documentação no repositório: branch de feature obrigatória, `git worktree` opcional, commits frequentes e controle humano na abertura de Pull Requests.

## 1. Preparação da Branch

1. **Verifique o contexto atual:**
   - `git branch --show-current` mostra a branch. Em `main`/`master` a guarda `git_workflow` bloqueia edição, commit e push: troque de branch antes de editar.
   - Compare `git rev-parse --git-dir` e `git rev-parse --git-common-dir`. Se forem diferentes, a sessão já está em uma worktree (criada pelo próprio agente ou irmã `../wt-<repo>-<slug>`): continue nela e **não** crie outra aninhada.
2. **Sincronize a branch base antes de ramificar (opcional):**
   - Em `main`/`master`, `git pull --ff-only origin main` (ou `master`) é permitido para sincronizar o checkout principal antes de criar uma nova branch ou worktree. `git pull` sem `--ff-only`, `git pull --rebase` e `git merge` permanecem bloqueados em `main`/`master`.
3. **Escolha onde trabalhar:**
   - **No checkout atual (padrão para uma única frente de trabalho):**
     ```bash
     git fetch origin
     git switch -c <feat|fix|chore>/<slug> origin/main
     ```
   - **Em worktree dedicada (opcional; recomendada para trabalho em paralelo ou quando o checkout tem mudanças de outra tarefa):**
     ```bash
     git fetch origin
     git worktree add ../wt-<repo>-<slug> -b <feat|fix|chore>/<slug> origin/main
     ```
   (Em repositórios locais sem remoto `origin`, use `main` como base.)
4. **Instale dependências por worktree, se usar uma:**
   - Execute `uv sync` (ou `pnpm install` / `npm ci`) dentro da própria worktree.
   - **Nunca** crie symlinks de `.venv` ou `node_modules` entre worktrees.

## 2. Cadência de Commit e Push

- **Commit livre:** após concluir uma tarefa relevante ou um fluxo com `verify --fast` (ou suíte/lint rápido) verde, faça `git add` seletivo e `git commit` na branch de feature.
- **Push livre em branch de feature:** `git push -u origin <feat|fix|chore>/<slug>` é livre para checkpoint remoto.
- **Proibido em `main`/`master`:** nunca edite, commite ou faça push direto para `main` ou `master`, no checkout principal ou em worktree.

## 3. Abertura de Pull Request (Fim da Demanda)

- **Nunca abra PR sem permissão explícita.**
- **Cheque defasagem contra `origin/main` antes de abrir PR:** evite regressão causada por worktree antiga verificando commits ausentes na branch atual:
  ```bash
  git fetch origin; git rev-list --left-right --count origin/main...HEAD
  ```
  Se o contador à esquerda (commits em `origin/main` ausentes em `HEAD`) for maior que `0`, integre `origin/main` na branch de feature (`git rebase origin/main` ou `git merge origin/main`) e reexecute `verify` antes de pedir abertura do PR.
- No fim da demanda, após `verify` completo verde (e `review` / `security-auditor` com `VEREDITO: PASS` em Tier 2):
  1. Em **OpenBot (modo hookless)**, não há hook local de confirmação: a trava de aprovação é sempre explícita via CLI (`pr_via_rest_api.py --request-approval`).
  2. Em **OpenBot (sem hooks)**, execute `pr_via_rest_api.py --request-approval`, registre `PR_PENDING_APPROVAL` via `workflows/spec_dag_runner.py mark-pr` e aguarde aprovação explícita no canal antes de executar com `--approved-by` e `--approval-ref`.
  3. Apresente sempre: resumo objetivo, lista de commits, saída real de `verify` e veredito da revisão.

### Fechamento Coordenado de PRs Sincronizados

Em entregas `cross-repo` ou em ondas `same-repo` coordenadas por `/data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py`, mantenha estritamente `1` sessão por repositório:

1. Confirme zero defasagem contra a base executando `git fetch origin; git rev-list --left-right --count origin/main...HEAD` e reexecute `verify` se houver rebase/merge.
2. Execute `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py parity --correlation-id <id>` e exija `PARITY VALID` antes de prosseguir.
3. Gere o bloco de vínculo com `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py pr-links --correlation-id <id> --participant <chave>` e peça aprovação explícita ao usuário via `pr_via_rest_api.py --request-approval`.
4. Após abrir o PR aprovado, registre-o com `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py record-pr --correlation-id <id> --participant <chave> --pr-number <N> --pr-url <URL> --head-sha <SHA>`. Caso o Ledger sinalize `cross_ref_pending` no PR irmão, atualize a descrição do PR irmão somente após confirmação explícita do usuário e finalize com `record-pr --cross-ref-synced`.

## 4. Limpeza Pós-Merge

- Após o merge do PR, `git pull --ff-only origin main` é permitido na `main`/`master` para sincronizar o checkout principal.
- Se usou worktree, nunca a apague com `rm -rf`; remova a worktree concluída e limpe worktrees órfãs:
  ```bash
  git worktree remove ../wt-<repo>-<slug>
  git worktree prune
  ```
- Liste `git worktree list` para identificar e limpar worktrees antigas/órfãs cujos PRs já foram mesclados.
