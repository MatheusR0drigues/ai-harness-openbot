# AGENTS.md

Contrato operacional para agentes de engenharia no **OpenBot** neste repositório (modo **hookless / CI-first**, `1 Gerente por repositório`, kit compartilhado em `/data/OpenBot/Shared/ai-harness-openbot`).
Este arquivo é um mapa enxuto (mantenha em até 150 linhas; limite rígido de 200). Detalhes vivem no Core Bundle local e nos packs em `.agents/rules/`, `.agents/agents/` e `.agents/skills/`.

## Projeto

Ainda não preenchido. Antes de iniciar trabalho de feature, registre propósito, usuários e escopo em `.agents/rules/product.md` (ou acione a skill `harness-setup` a partir do repositório fonte `ai-harness`).

## Stack

Ainda não definida. Execute `harness-setup` para configurar `.harness/config.toml` e ativar os packs aplicáveis entre os 15 disponíveis (`python`, `node`, `web-ui`, `web-bff`, `research-guard`, `data-engineering`, `data-contracts`, `api-contracts`, `bi-pbip`, `terraform`, `azure-cloud`, `ai-engineering`, `github`, `release-craft`, `chatbot-agents`). O runtime de hooks e gates usa apenas biblioteca padrão Python (`>= 3.11`).

## Comandos

Em sistemas Unix onde `python` apontar para Python 2 ou não existir, utilize `python3` nos comandos abaixo. A trava de CI roda em `.github/workflows/harness-verify.yml`.

| Objetivo | Comando |
| :--- | :--- |
| Gate completo (antes de concluir entrega) | `python .harness/runtime/verify.py` |
| Gate parcial entre tarefas (`--fast`) | `python .harness/runtime/verify.py --fast` |
| Diagnóstico do ambiente | `python .harness/runtime/doctor.py` |
| Varredura de segredos | `python .harness/runtime/check_secrets.py` |
| Varredura de conteúdo não confiável | `python .harness/runtime/check_untrusted.py` |
| Auditoria de baseline de controles | `python .harness/runtime/check_controls.py` |
| Varredura estática de riscos de código | `python .harness/runtime/check_code_risks.py` |
| Validação de especificações | `python .harness/runtime/validate_spec.py --all` |
| Verificação estrutural do harness | `python .harness/runtime/check_structure.py` |

## Topologia do Repositório

- `.agents/rules/`: Core Bundle (`security.md`, `ai-security.md`, `behavior.md`, `testing.md`), regras locais (`product.md`, `tech.md`, `structure.md`, `anti-patterns.md`) e regras de packs (máximo de `24000` bytes por arquivo).
- `.agents/agents/`: 5 subagentes core (`researcher`, `planner`, `implementer`, `code-reviewer`, `security-auditor`) mais eventuais especialistas locais criados no repositório.
- `.agents/skills/`: 6 skills de workflow do Core Bundle (`spec-fast-track`, `spec-driven`, `review`, `fix-bug`, `write-tests`, `git-worktree-flow`) e skills dos packs.
- `.github/workflows/harness-verify.yml`: gate obrigatório de CI OpenBot projetado pelo `init`.
- `specs/<feature>/`: especificações `spec-driven` (`requirements.md`, `design.md`, `tasks.md`, `progress.md`).
- `.harness/runtime/`: runtime `stdlib-only` de hooks, guardas e sensores determinísticos.
- `.harness/core.toml` e `.harness/config.toml`: baseline de controles e configuração local do projeto.
- `docs/context/<arquivo>.md`: contexto topológico sob demanda em repositórios de domínio rico (Perfil 3: catálogos, pipelines, integrações).
- `contracts/<dominio>.*` ou `schemas/<dominio>.*`: contratos consumidos em produção (nunca dentro de `.agents/`).
- `docs/adr/`: registros de decisões arquiteturais.

## Convenções Críticas

- **Zero credenciais hardcoded:** use variáveis de ambiente, vaults ou ADC/OIDC; nunca imprima segredos nem dados pessoais (PII) em logs ou prompts.
- **Evidência ou zero:** nunca declare conclusão, correção ou aprovação sem saída real de comando executado após a última edição ou referência exata `arquivo:linha`.
- **Integridade de sensores:** nunca afrouxe asserções, marque `skip` ou edite guardas/testes apenas para forçar passagem verde.
- **Segurança de código:** proibido `eval`/`exec`, desserialização com `pickle`, `shell=True` e TLS com `verify=False`.
- **Git e PR:** trabalhe sempre em branch de feature, nunca em `main`/`master`; a worktree dedicada (`../wt-<repo>-<slug>`) é opcional; commit após tarefa com `verify --fast` verde e push em branch de feature são livres; abrir PR exige permissão explícita no fim da demanda.

## Comportamento do Agente

- Leia os arquivos relevantes antes de editar; declare premissas e pergunte objetivamente se houver ambiguidade de contrato.
- Faça mudanças cirúrgicas no escopo exato pedido; preserve comentários e docstrings alheios à mudança.
- **Ciclo anti-loop:** após 2 falhas consecutivas na mesma abordagem, pare imediatamente, analise a causa raiz e mude a estratégia ou consulte o usuário.
- Em tarefas não triviais ou de contexto longo, releia explicitamente o diff antes de finalizar (`git diff --stat` e inspeção das alterações).

## Fluxo de Trabalho

1. **Tier 0 (Micro — 1–2 arquivos triviais):** edição direta + `python .harness/runtime/verify.py --fast` + inspeção do diff.
2. **Tier 1 (Fast-Track — até 3–5 arquivos sem contrato/segurança):** plano curto inline (`spec-fast-track`, sem criar pasta de spec), delegação em `flash` (escala para `inherit` após 1 falha de gate), `python .harness/runtime/verify.py --fast` e `git diff --stat`.
3. **Tier 2 (`spec-driven` completo):** feature, contrato, segurança ou `>5` arquivos exigem novo tópico dedicado via `openbot.start_task` (mantendo o `Main chat` limpo na `main`), `specs/<feature>/`, orquestração em ondas via `run_workflow` (`/data/OpenBot/Shared/ai-harness-openbot/workflows/spec_dag_runner.py`), `python .harness/runtime/verify.py`, `git diff --stat` e revisão independente (`code-reviewer` + `security-auditor`).
4. **Bug:** skill `fix-bug`; o teste de regressão automatizado é escrito antes da correção e precisa reproduzir a falha; o bug não trivial vira entrada no Registro de erros.

## Critério de Pronto

- Requisitos e critérios de aceite aplicáveis cobertos por testes determinísticos (sem rede real, relógio real ou `sleep` longo).
- `python .harness/runtime/verify.py` retornando código `0` após a edição final.
- `git diff --stat` auditado sem arquivos fora do escopo ou segredos residuais.

## Mapa de Conhecimento

- **Camada Quente (`always_on`):** `AGENTS.md`, `.agents/rules/security.md`, `.agents/rules/ai-security.md`, `.agents/rules/product.md`, `.agents/rules/tech.md`, `.agents/rules/structure.md`.
- **Camada Morna (`model_decision` / `glob`):** `.agents/rules/behavior.md`, `.agents/rules/testing.md`, regras de packs em `.agents/rules/` e skills em `.agents/skills/`.
- **Camada Fria (sob demanda):** subagentes em `.agents/agents/`, `docs/context/<arquivo>.md` (quando Perfil 3) e decisões arquiteturais em `docs/adr/`.
- **Registro de erros (sob demanda):** `.agents/rules/anti-patterns.md`; projeto com registro próprio troca este caminho.
- **Baseline de controles:** `.harness/core.toml` e `.harness/config.toml`.
- **Kit compartilhado OpenBot:** `/data/OpenBot/Shared/ai-harness-openbot`.
