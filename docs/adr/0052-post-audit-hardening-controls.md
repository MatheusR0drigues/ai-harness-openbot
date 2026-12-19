# ADR-0052: Endurecimento Pós-Auditoria em Guardas, Gates Offline e Validação de Specs

- Status: Accepted
- Date: 2026-12-19

## Contexto

Uma auditoria empírica sobre três repositórios consumidores (`307` commits, `63` bugfixes/corretivos, `41` escapes pós-merge — dos quais `36/41`, ou `87,8%`, ocorreram após `VEREDITO: PASS` prévio — e `199` turnos de autorização) evidenciou lacunas recorrentes que devem ser endereçadas no `ai-harness` upstream seguindo o princípio *Ratchet* (sensores determinísticos antes de revisores LLM), preservando `stdlib-only` (`>= 3.11`) e sem acoplar o core a domínios específicos:

1. Falso positivo de `plan.json` em `harness/packs/terraform/scripts/terraform_guard.py`, bloqueando arquivos homônimos inofensivos fora de contexto Terraform (como `specs/<feature>/plan.json` e `.system_generated/swarm/plan.json`).
2. Ausência de validação estática offline para tamanho de `revision` (`VARCHAR(32)`) e grafo de migrações Alembic em projetos Python, e para boas práticas determinísticas em workflows do GitHub Actions.
3. Lacuna na validação de specs Tier 2 concluídas em `scripts/harness/validate_spec.py`, permitindo fechar `tasks.md` sem evidência explícita de revisão independente (`VEREDITO: PASS`) em `progress.md`.
4. Necessidade de checklists objetivos em regras e skills dos packs (testes, Web-UI/Playwright, Terraform, Web-BFF e API Contracts) e decisão explícita sobre `tf-format` e monorepos Node.

## Decisão

1. **D1 — `plan.json` contextual em `harness/packs/terraform/scripts/terraform_guard.py`:**
   - Remover `plan.json` de `STRICT_SENSITIVE_GLOB_SAMPLES`, mantendo bloqueio incondicional para `.tfstate`, `.tfstate.*`, `.tfvars`, `.tfvars.json`, `tfplan` e `*.tfplan` (exceto `.tfvars.example`).
   - Exigir contexto Terraform para bloquear `plan.json` (incluindo globs compatíveis): diretório pai imediato com `*.tf`, `*.tofu` ou `.terraform/`, qualquer segmento de diretório em `{"terraform", "tofu", "infra", ".terraform"}`, ou comando shell invocando `terraform`/`tofu`, com normalização lógica e `os.path.realpath` fail-closed em `OSError`.
2. **D2 — Gate offline `py-alembic` em `harness/packs/python/scripts/check_alembic_migrations.py`:**
   - Registrar `py-alembic` em `harness/packs/python/pack.toml` com `group = "stack"`, `fast = true` e `requires_glob = "**/migrations/versions/*.py"`.
   - Implementar inspeção estática `stdlib-only` via `ast.parse` (sem importar nem executar código do projeto), validando `len(revision) <= 32` (`VARCHAR(32)`), unicidade de `revision`, integridade de `down_revision` (incluindo *merge revisions*) e unicidade de `head`.
3. **D3 — Gate offline `github-workflows-lint` em `harness/packs/github/scripts/check_github_workflows.py`:**
   - Registrar `github-workflows-lint` em `harness/packs/github/pack.toml` com `group = "stack"`, `fast = true` e `requires_glob = ".github/workflows/*.y*ml"`.
   - Implementar parser linear `stdlib-only` (sem `PyYAML`) verificando `\t` em indentação YAML, `uses:` externo com SHA-40 (aceitando `./` local e `docker://...@sha256:`), proibição de `permissions: write-all`, exigência de `permissions:` explícito (topo ou job) e `persist-credentials: false` em `actions/checkout`, aceitando exceção auditável `# workflow-lint: allow <regra> - <motivo>`.
4. **D4 — Verificação de `VEREDITO: PASS` em `scripts/harness/validate_spec.py`:**
   - Exigir `VEREDITO: PASS` real em `progress.md` (ignorando blocos cercados, comentários HTML, checklists abertas, linhas `Próximo passo`/`Next step`, linhas com `VEREDITO: FAIL` e prosa negativa/aguardando) para specs Tier 2 elegíveis concluídas (todas as tarefas obrigatórias `[x]`) e espelhar a implementação byte-a-byte em `plugin/scripts/validate_spec.py`.
   - Manter a lista congelada `LEGACY_EXEMPT_SPECS` contendo exatamente `api-contracts-and-multi-repo-harness`, `git-guard-history-and-msys-paths`, `optional-worktree` e `public-release-sanitization` (`22/26` specs antigas já possuíam marcador real; `optional-worktree` só continha `VEREDITO: PASS` em checklist aberta `- [ ] Gate 4`).
5. **D5 — Atualização de `harness/baseline.json` ([ADR-0014](0014-tamper-detection-baseline.md)):**
   - Atualizar `harness/baseline.json` via `scripts/harness/check_tamper.py --update` após alterar `validate_spec.py`. Observação: `terraform_guard.py` não está em `harness/baseline.json`.
6. **D6 = A — Sem `tf-format` obrigatório em `harness/packs/terraform/pack.toml`:**
   - Não adicionar `tf-format` obrigatório em `harness/packs/terraform/pack.toml`; manter apenas recomendação opt-in em `terraform.md` e `terraform-iac/SKILL.md`.
7. **D7 = A — `requires_glob = "package.json"` na raiz em `harness/packs/node/pack.toml`:**
   - Manter `harness/packs/node/pack.toml` com `requires_glob = "package.json"` na raiz nesta entrega e documentar override em `harness.toml` para monorepos (ex.: `web/package.json`).
8. **D8 — Hardening de regras e skills (P2):**
   - Atualizar regras e skills preservando `<= 200` linhas em `AGENTS.md` e `plugin/rules/AGENTS.md`, `< 24000` bytes em `plugin/rules/*.md`, ausência de `pro` isolado em `plugin/skills/**/*.md`, linguagem agnóstica em `plugin/rules/testing.md` e compatibilidade com os exportadores Claude Code e OpenBot.

## Consequências

- **Impacto positivo:** arquivos `plan.json` fora de contexto Terraform deixam de sofrer falso positivo sem reduzir proteção em contexto Terraform; falhas recorrentes em Alembic e GitHub Actions passam a ser bloqueadas localmente em gate rápido offline; specs Tier 2 concluídas sem revisão independente (`VEREDITO: PASS`) passam a falhar em `validate_spec.py`.
- **Trade-offs aceitos:**
  - `check_github_workflows.py` cobre o subconjunto determinístico sem `PyYAML` (validação YAML completa com âncoras/aliases segue dependendo de `actionlint` em CI).
  - `py-alembic` realiza inspeção AST estática e não executa PostgreSQL real.
  - `harness/packs/*/scripts/` segue fora de `harness/baseline.json` (coberto por testes, revisão independente e este ADR); monorepos Node sem `package.json` na raiz requerem override no `harness.toml` do projeto.
