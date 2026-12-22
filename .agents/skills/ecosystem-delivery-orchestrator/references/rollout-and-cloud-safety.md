# Segurança de Rollout, Infraestrutura Cloud e Limpeza Pós-Merge

Regras operacionais para promoções multi-repositório seguras em conformidade com `OWASP ASI02` (menor agência e uso seguro de ferramentas) e `OWASP ASI03` (privilégio mínimo e isolamento de credenciais).

## 1. Ordem Topológica de Rollout Cross-Repo

Respeite a ordem topológica produzida por `/data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/ecosystem_ops.py batch-plan` segundo `cross_repo_deps`:

1. **Pré-requisitos de infraestrutura (quando declarados em `cross_repo_deps`):** apenas recursos base exigidos pelo código (ex.: novo tópico/fila, parâmetro ou permissão aditiva sem remover recursos ativos).
2. **Lote 1 (`code`):** bibliotecas compartilhadas e produtores de contrato primeiro, seguidos pelos consumidores após validação de sidecars `.sha256` e testes de contrato.
3. **Lote 2 (`iac`):** políticas restritivas, remoção de recursos legados e ajustes FinOps aplicados somente após todos os serviços dependentes do Lote 1 estarem saudáveis.

## 2. Verificação Live Pré-Merge e Isolamento de Credenciais

- **Verificação pré-merge somente leitura:** antes de promover dependentes ou aprovar o merge final, execute checagens de leitura (*health check*, `git-parity --remote-check`, validação de endpoints ou contratos em staging) com timeouts explícitos.
- **Credenciais efêmeras por sessão:**
  - Operações GitHub usam `--gh-user` no `ecosystem_ops.py` (token resolvido em memória apenas no `GH_TOKEN` do subprocesso; proibido `gh auth switch`).
  - Operações cloud/Terraform usam OIDC/Workload Identity ou ADC por ambiente/projeto, sem chaves estáticas nem alteração de perfis globais do usuário.
  - Nunca registre tokens, cabeçalhos `Authorization` ou PII real em logs, notas de rollout ou saídas (`LLM02`).

## 3. Segregação Plan vs. Apply em Terraform (`terraform-iac`)

- **Sempre separar `plan` de `apply`:** execute `terraform fmt -check`, `terraform validate` e `terraform plan -out=tfplan` (em área temporária fora do Git) para inspeção humana do diff de infraestrutura.
- **Trava obrigatória (`ASI02` / `ASI03`):** é proibido executar `terraform apply`, `terraform destroy` ou qualquer mutação direta em nuvem sem aprovação humana explícita no Gate Humano 2.
- **Recuperação determinística de falha parcial:** se um `apply` autorizado falhar parcialmente no meio de um lote:
  1. Interrompa imediatamente os dependentes na fila topológica.
  2. Inspecione o estado atual (`terraform state list` / erro real retornado) sem forçar `unlock` ou remoção manual precipitada.
  3. Recupere de forma cirúrgica (ex.: corrigindo o recurso específico com `terraform apply -target=<recurso>` após aprovação humana ou revertendo a mudança incompatível) antes de retomar o rollout.

## 4. Limpeza Pós-Merge Segura (`cleanup-worktrees`)

Após confirmação de merge dos PRs, remova worktrees residuais usando exclusivamente `/data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/ecosystem_ops.py cleanup-worktrees` em duas etapas obrigatórias:

1. **Simulação padrão (`--dry-run`):** execute sem `--apply` para conferir os caminhos validados contra `git worktree list --porcelain` e confirmar que o checkout principal não foi incluído:
   ```bash
   python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/ecosystem_ops.py cleanup-worktrees --repo <dir-repo> --paths <wt1,wt2> --json
   ```
2. **Aplicação segura (`--apply`):** somente após revisar o dry-run, execute com `--apply` (adicionando `--delete-branches` apenas quando as branches já estiverem mescladas; o script usa estritamente `git worktree remove` e `git branch -d`, nunca `-D` nem remoção recursiva de diretório, e finaliza com `git worktree prune`).

## 5. Fechamento Opcional de Release e Comunicação

Após a limpeza pós-merge e consolidação na branch principal, opcionalmente acione:

- `changelog-patch-notes`: para gerar entrada factual no `CHANGELOG.md` e Patch Notes baseados no diff real consolidado.
- `product-video-tutorial`: para produzir vídeo tutorial ou patch note da entrega em 2 estágios (`--mode draft` gratuito antes do Gate humano para `--mode studio`).
