---
name: conventional-commits-pr
description: "Padroniza commits atômicos no formato Conventional Commits 1.0.0 e descrições estruturadas de Pull Requests com resumo, raio de impacto, evidência real de sensores e plano de rollback. Use ao preparar commits, revisar histórico de branch ou redigir descrição de PR."
---

# Conventional Commits e Anatomia de Pull Request (`conventional-commits-pr`)

Garante histórico Git legível por humanos e automações de release, além de Pull Requests auditáveis baseados em evidência real.

## 1. Formato de Commit (Conventional Commits 1.0.0)

```text
<tipo>(<escopo-opcional>)[!]: <resumo curto no imperativo, sem ponto final>

[corpo opcional: o porquê da mudança e decisões de trade-off]

[rodapé opcional: BREAKING CHANGE: <descrição> | Refs: #<id>]
```

- **Tipos permitidos:** `feat` (nova funcionalidade), `fix` (correção de defeito), `docs` (documentação), `test` (testes), `refactor` (refatoração sem alterar comportamento externo), `perf` (desempenho), `build` (dependências/build), `ci` (pipelines), `chore` (manutenção).
- **Regras de atomicidade:**
  1. Um commit por fatia lógica concluída, sempre após os sensores rápidos (`verify --fast` ou testes/lint) passarem.
  2. Nunca inclua arquivos não solicitados, arquivos `.env*` ou logs temporários no stage (`git diff --cached --stat` antes do commit).
  3. Mudanças de contrato público ou remoção de campo/endpoint exigem `!` e rodapé `BREAKING CHANGE:`.

## 2. Anatomia Obrigatória de Pull Request

Antes de abrir um PR (sempre após confirmação explícita do usuário conforme `git-worktree-flow`), estruture o corpo com as 5 seções abaixo:

```markdown
## Resumo
- O que mudou e qual problema resolve (1 a 3 bullets objetivos).

## Raio de Impacto e Contratos
- Superfícies tocadas (rotas, esquemas, CLI, configuração) ou "Sem quebra de contrato público".

## Evidência de Verificação
- Comando exato executado após a última edição e resultado real (ex.: `verify.py` -> `ALL GATES PASSED`).
- O que não pôde ser verificado neste ambiente (quando aplicável).

## Plano de Rollback
- Como reverter com segurança (`git revert <sha>` ou passos de migração reversa).

## Checklist
- [ ] Zero credenciais hardcoded ou PII real
- [ ] Testes determinísticos cobrindo os critérios de aceite
- [ ] Documentação / ADR atualizada quando arquitetura ou controle mudou
```

## 3. Regras Inegociáveis

- **Proibido inventar saída de teste ou omitir falhas:** se um check dependeu de ação manual do usuário (ex.: atualizar baseline de integridade), destaque em bloco visível antes do merge.
- **Idioma consistente:** mantenha títulos/seções de PR e commits alinhados à convenção já adotada pelo repositório.
