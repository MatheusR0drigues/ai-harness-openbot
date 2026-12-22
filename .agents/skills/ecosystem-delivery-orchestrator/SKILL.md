---
name: ecosystem-delivery-orchestrator
description: "Orquestrador de entrega multi-repositório em Lote 1 (code) e Lote 2 (iac): gera plano topológico via ecosystem_ops.py batch-plan, serializa hotspots (single-writer), limita a 1 executor por repositório em worktree dedicada, compõe as skills do harness sem duplicação e exige revisão independente e Gate Humano 2 antes de PR/deploy e cleanup-worktrees. Use após triagem aprovada no Gate Humano 1."
---

# Orquestração de Entrega Multi-Repositório (`ecosystem-delivery-orchestrator`)

Coordena a entrega de mudanças aprovadas entre múltiplos repositórios em lotes determinísticos (`code` e `iac`), compondo as skills especializadas do harness sem duplicar suas regras internas.

- **Protocolo de despacho e paralelismo entre plataformas:** [Orquestração por Plataforma](references/platform-orchestration.md)
- **Rollout topológico, Terraform Plan/Apply, travas e limpeza:** [Segurança de Rollout e Cloud](references/rollout-and-cloud-safety.md)

## 1. Pré-Condição e Plano Determinístico (`batch-plan`)

1. **Verificar aprovação no Gate Humano 1:** confirme que já existe um manifesto `audit-candidates.json` (`schema_version = "1.0"`) com os `ID`s explicitamente aprovados pelo humano. Se ainda não houver manifesto ou aprovação, carregue [ecosystem-audit-triage](../ecosystem-audit-triage/SKILL.md) primeiro e não inicie edições.
2. **Gerar o plano de execução:**
   ```bash
   python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/ecosystem_ops.py batch-plan --manifest <caminho-audit-candidates.json> --worktree-parent .. --json
   ```
3. **Invariantes obrigatórias do plano:**
   - **Lote 1 (`code`) e Lote 2 (`iac`):** mudanças de aplicação/testes/contratos (`code`) são separadas de infraestrutura declarativa (`iac`).
   - **Serialização de *hotspots* (*single-writer*):** se duas ou mais candidatas do mesmo repositório tocam um arquivo comum em `touched_files`, o `batch-plan` emite `hotspots[]` e força serialização estrita (`code` precede `iac`; sem escrita simultânea).
   - **No máximo `1` executor por repositório:** cada repositório ativo opera com `max_executors_per_repo = 1`, sempre em worktree dedicada (`../wt-<repo-slug>-<batch-slug>-code` ou `../wt-<repo-slug>-<batch-slug>-iac`).
   - **Ordem topológica:** respeitar rigorosamente `cross_repo_deps` antes de promover repositórios dependentes.

## 2. Composição de Skills (Sem Duplicação)

Delegue cada etapa especializada à respectiva skill existente do harness:

| Etapa do Ciclo | Skill Composta | Responsabilidade Delegada |
| :--- | :--- | :--- |
| Triagem e manifesto inicial | [ecosystem-audit-triage](../ecosystem-audit-triage/SKILL.md) | Coleta read-only (`gh-issues`, `git-parity`), calibração `P0`–`P3`/FinOps e `audit-candidates.json` |
| Branches, worktrees e closeout PR | [git-worktree-flow](../git-worktree-flow/SKILL.md) | Isolamento em branch de feature/worktree, paridade e fluxo coordenado de PR |
| Correção de defeitos | [fix-bug](../fix-bug/SKILL.md) | Teste de regressão que falha antes da correção, causa raiz e mudança mínima |
| Cobertura de testes | [write-tests](../write-tests/SKILL.md) | Testes unitários/integração determinísticos (`tmp_path`, sem rede ou `sleep`) |
| Contratos entre repositórios | [cross-repo-handoff](../cross-repo-handoff/SKILL.md) | Handoff Brief extrativo, hashes `.sha256` LF e `spec_sync.py` |
| Auditoria independente | [review](../review/SKILL.md) | Revisão em contexto novo via `code-reviewer` e `security-auditor` (`VEREDITO: PASS`) |
| Infraestrutura Terraform (Lote 2) | [terraform-iac](../terraform-iac/SKILL.md) | State remoto, OIDC/ADC sem segredos no tfstate e segregação `plan` vs. `apply` |
| Notas de versão (opcional pós-merge) | [changelog-patch-notes](../changelog-patch-notes/SKILL.md) | `CHANGELOG.md` Keep a Changelog e Patch Notes factuais do diff real |
| Vídeo de release/tutorial (opcional) | [product-video-tutorial](../product-video-tutorial/SKILL.md) | Pipeline em 2 estágios (`--mode draft` -> gate -> `--mode studio`) pós-entrega |

## 3. Fluxo de Execução, Gates e Limpeza Pós-Merge

1. **Executar Lote 1 (`code`) respeitando `1` executor/repo:** cada worktree segue `fix-bug`/`write-tests`/`cross-repo-handoff` e roda `verify.py` (ou `verify.py --fast` entre tarefas e `verify.py` completo ao concluir). Consulte [references/platform-orchestration.md](references/platform-orchestration.md) para escolher entre Modo A (1 sessão/repo) e Modo B (orquestrador multi-worktree).
2. **Revisão independente em contexto novo:** após `verify.py` verde, acione `code-reviewer` e `security-auditor` (quando houver superfície sensível, credenciais, subprocessos ou IaC) em contexto limpo até obter `VEREDITO: PASS`.
3. **Executar Lote 2 (`iac`) após pré-requisitos:** siga [terraform-iac](../terraform-iac/SKILL.md) e [references/rollout-and-cloud-safety.md](references/rollout-and-cloud-safety.md) mantendo `plan` em leitura e bloqueando `apply` até aprovação humana.
4. **Gate Humano 2 (Obrigatório — `OWASP ASI02 / ASI03`):** peça autorização explícita do humano antes de abrir qualquer PR, realizar merge, executar `terraform apply` ou aplicar mutação em nuvem.
5. **Limpeza pós-merge via `cleanup-worktrees` (`--dry-run` primeiro):** após merge confirmado, simule sempre primeiro sem `--apply` e só então execute a remoção validada:
   ```bash
   python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/ecosystem_ops.py cleanup-worktrees --repo <dir-repo> --paths <wt1,wt2> --json
   python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/ecosystem_ops.py cleanup-worktrees --repo <dir-repo> --paths <wt1,wt2> --delete-branches --apply --json
   ```
   O utilitário bloqueia o checkout principal, symlinks e alvos ausentes de `git worktree list --porcelain`, usando apenas `git worktree remove` e `git branch -d` (nunca `-D`).
