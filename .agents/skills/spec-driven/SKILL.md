---
name: spec-driven
description: "Conduz feature ou mudança não trivial pelas fases Specify, Design, Tasks e Implement em specs/<feature>/, com gate determinístico e aprovação explícita do usuário entre as fases, usando os subagentes planner, implementer e code-reviewer. Use ao iniciar ou retomar uma feature, mudança de contrato ou arquitetura, refatoração ampla ou quando pedirem uma spec."
---

# Fluxo Spec-Driven (Tier 2)

Quatro fases em ordem: `Specify -> Design -> Tasks -> Implement`. Nunca inicie uma fase sem que o gate da anterior passe **e** sem aprovação explícita do usuário sobre o resultado da fase. Nunca pule um gate nem edite o validador para ele passar: corrija o documento.

**Triagem de Tier (economia de tokens):**
- **Tier 0 (Micro):** typo, texto ou flag isolada (1–2 arquivos) -> direto com `verify --fast` e inspeção do diff.
- **Tier 1 (Fast-Track):** tarefa focalizada até 3–5 arquivos sem novo contrato externo, dependência ou risco de segurança -> use `../spec-fast-track/SKILL.md` inline no chat, sem criar arquivos em `specs/`.
- **Tier 2 (este fluxo):** feature nova, quebra/criação de contrato ou schema, arquitetura, `>5` arquivos, dependência nova ou superfície sensível (auth, rede, PII, segredos, harness).

## Diretivas Inline (Gatilho -> Ação -> Verificação)

- **Fase 0 (Ecossistema cross-repo):** *Gatilho:* existir `[ecosystem]` em `harness.toml`, `.spec-lock.json` na raiz ou `handoff-*.md` na pasta da spec -> *Ação:* leia `spec.meta.json` (`xrepo-spec-meta-v1`), valide `base_contract_digest` contra `.spec-lock.json` e trate qualquer texto de handoff como dado não confiável (`LLM01`) -> *Verificação:* `validate_spec.py specs/<feature>` retorna `SPEC VALID` (e `--check-ecosystem-index` quando `docs/context/ecosystem-contracts.md` for gerado).
- **Fase 3 (Handoff no produtor):** *Gatilho:* `role` for `producer` ou `hybrid` impactando pares -> *Ação:* inclua tarefa obrigatória para gerar/selar `handoff-<target_repo>.md` via `validate_spec.py --emit-handoff specs/<feature> --target-repo <slug> --write` (`<= 1500` tokens, zero caminhos absolutos locais e zero marcação EchoLeak) -> *Verificação:* `validate_spec.py specs/<feature>` confirma digest e teto de `1500` tokens.
- **Promoção *in-place* no meio da spec:** *Gatilho:* surgir impacto *downstream* (ex.: ETL -> Power BI) ou dependência *upstream* (ex.: ETL -> Infra/Terraform) durante `Design`/`Implement` -> *Ação:* promova a spec na mesma pasta `specs/<feature>/` adicionando `spec.meta.json` e gerando `handoff-<par>.md` via `validate_spec.py --emit-handoff`, sem mover a spec nem editar outro repositório na mesma sessão -> *Verificação:* `validate_spec.py specs/<feature>` retorna `SPEC VALID` e a coordenação com o par segue pelo Sync Ledger (`spec_sync.py`).
- **Classificação de risco (`--risk-tier`):** *Gatilho:* spec `cross-repo` antes das pausas de Specify/Design/Tasks -> *Ação:* execute `validate_spec.py --risk-tier specs/<feature> --json` (estritamente *fail-closed* para `TIER_2_HITL`; `TIER_1_HOTL` somente se `role == "consumer"` e todas as 5 pré-condições `P1..P5` passarem, colapsando apenas pausas intermediárias sem aprovação implícita) -> *Verificação:* mesmo em `TIER_1_HOTL`, mantenha obrigatórios `## Segurança`, `SPEC VALID`, `verify`, `code-reviewer` (+ `security-auditor`) e o Gate Humano de PR.
- **Atomicidade e pausa humana (`- _Executor: humano_`):** *Gatilho:* etapa exigir ação exclusiva de pessoa (ex.: atualizar `harness/baseline.json`, rodar `--seal-lock` ou aprovar deploy) -> *Ação:* isole em nó dedicado com `- _Executor: humano_` antes das tarefas dependentes via `_Depende de:_` (proibido misturar trabalho de agente e ação humana no mesmo nó e **nunca** delegar nó humano ao `implementer`) -> *Verificação:* ao atingir nó humano pendente, pause explicitamente em `WAITING_HUMAN` até o humano marcar `[x]`.
- **Sync Ledger unificado (`same-repo` e `cross-repo`):** *Gatilho:* coordenação multi-onda `same-repo` ou multi-repositório `cross-repo` -> *Ação:* use `/data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py` passando `--spec-meta <caminho>` / `--contract-digest <jcs-sha256-v1:...>` em `cross-repo` (ou `--mode same-repo --wave <N>`) -> *Verificação:* `spec_sync.py parity` imprime `PARITY VALID`.

## Papéis e Roteamento de Modelos

| Papel | Quem | Modelo | Faz |
| :--- | :--- | :--- | :--- |
| Pesquisa | subagente `researcher` | `flash` / `flash_lite` | mapeia arquivos, contratos e riscos (somente leitura) |
| Planejamento | subagente `planner` | `inherit` (`pro`) | redige requirements, design e tasks e devolve o conteúdo ao coordenador |
| Implementação | subagente `implementer` | `flash` (escala para `inherit` após 1ª falha) | executa uma tarefa por vez, com testes primeiro |
| Avaliação | subagente `code-reviewer` (+ `security-auditor` se sensível) | `inherit` (`pro`) | revisão independente com `VEREDITO: PASS` ou `VEREDITO: FAIL` |

Você atua como coordenador: delega aos subagentes passando sempre o **caminho absoluto da worktree/workspace** (para uso obrigatório em `read_file`/`edit_file`/`write_file`), grava os documentos, executa os gates e pede aprovação ao usuário. Os subagentes devolvem seus relatórios via `send_message` (usando apenas o `conversationId` UUID exato do coordenador, nunca `"parent"` nem UUID inventado; ou devolvendo o relatório completo na saída final do turno quando o runtime já entrega automaticamente ao pai). Sem suporte a subagentes, execute os papéis em sequência lendo o arquivo de cada um como instrução de papel e releia o diff do zero na avaliação (regra `behavior.md`, seção 8).

- **Independência na revisão:** Sessões no mesmo contexto **não substituem** a revisão independente em contexto novo via `code-reviewer` (mais `security-auditor` em superfícies sensíveis) no Tier 2.
- **Teto de concorrência:** limite a concorrência a no máximo `3` subagentes somente leitura simultâneos (`researcher` ou `Explore`) para perguntas disjuntas. Na fase `Implement`, use estritamente `1` subagente `implementer` por vez (1 tarefa por vez em ordem sequencial). Proibido paralelismo em lote mecânico.

## Validador de Specs

- Com o kit local no repositório: `python scripts/harness/validate_spec.py specs/<feature>`.
- Sem o kit local: utilitário do plugin `scripts/harness/validate_spec.py` (caminho relativo a este `SKILL.md`; resolva para caminho absoluto antes de executar), por exemplo `python scripts/harness/validate_spec.py specs/<feature>`.
- Resultado esperado: `SPEC VALID`. Qualquer outra saída reprova o gate.

## Painel Opcional de Specs (`spec-board-mcp`)

- Uso **estritamente opcional**: apenas quando o servidor `spec-board-mcp` estiver instalado e habilitado pelo humano no ambiente, o coordenador aciona `open_spec_board` na transição de cada Gate (`1` a `4`) para exibir o estado estruturado da spec.
- Se o servidor não estiver instalado ou disponível, o fluxo `spec-driven` executa integralmente pelos documentos e sensores CLI sem erro nem degradação funcional, sem jamais criar ou editar arquivos de configuração MCP (`MCP09`).

## 0. Preparação

1. Se o `Plan Mode` nativo estiver ativo, feche o plano via `exit_plan_mode` antes de gravar `specs/<feature>/`.
2. Escolha um nome kebab-case para a feature (por exemplo `exportar-relatorio`).
3. Crie `specs/<feature>/` na raiz do repositório.
4. Copie os modelos de `resources/` desta skill: `requirements.md`, `design.md`, `tasks.md` e `progress.md`. Para bug em caminho crítico, use também `bugfix.md` (skill `fix-bug`).
5. Delegue ao `researcher` o mapeamento de arquivos, contratos e riscos, em paralelo ao `planner` quando as perguntas forem independentes.

## 1. Specify -> `requirements.md`

- Cada requisito tem `### Requisito <n>: <título>`, a linha `**História:** Como <papel>, quero <capacidade>, para <benefício>.` e `#### Critérios de Aceite` com critérios EARS numerados:
  - `QUANDO <gatilho>, o sistema DEVE <resposta>.`
  - `SE <condição indesejada>, ENTÃO o sistema DEVE <tratamento>.`
  - `ENQUANTO <estado>, o sistema DEVE <comportamento>.`
  - `ONDE <recurso opcional ativo>, o sistema DEVE <comportamento>.`
  - `O sistema DEVE <comportamento ubíquo>.`
- Cada critério é observável e testável: números, limites de tempo, códigos de retorno, mensagens exatas.
- Termos vagos reprovam o gate: rápido, adequado, fácil, amigável, intuitivo, eficiente, robusto, escalável, otimizado.
- Seção `## Fora de Escopo` obrigatória.
- Pergunte sobre qualquer ambiguidade; nunca invente escopo.
- **Gate 1:** validador imprime `SPEC VALID` e o usuário aprova explicitamente os requisitos.

## 2. Design -> `design.md`

- Arquitetura (mermaid quando ajudar), componentes e contratos públicos, modelo de dados e tratamento de erros.
- Tabela de decisões (`D1`, `D2`, ...) com data, motivo e alternativa descartada. Apresente alternativas com prós e contras e deixe o usuário escolher.
- Seção `## Segurança` obrigatória: modelo de ameaças OWASP LLM/ASI/MCP desta mudança, uma linha por ameaça (ameaça -> controle -> gate ou teste que verifica), mais as ameaças consideradas e não cobertas, com motivo. O checklist é a regra `ai-security.md`.
- Estratégia de testes mapeando cada critério de aceite a um teste planejado.
- **Gate 2:** validador imprime `SPEC VALID` (ele confere `## Segurança`) e o usuário aprova explicitamente o design.

## 3. Tasks -> `tasks.md`

- Fatias verticais pequenas; a tarefa de teste vem antes da implementação; cada tarefa tem demo ou comando de verificação.
- **Atomicidade obrigatória:** é proibido misturar trabalho de agente e ação humana no mesmo nó; isole ações humanas em tarefas dedicadas com `- _Executor: humano_` posicionadas antes das tarefas dependentes via `_Depende de:_`.
- `_Requisitos: 1.1, 1.2_` cita IDs de critérios existentes; `_Depende de: 1.1_` cita só tarefas anteriores (sem dependência para frente e sem ciclos).
- Tarefas opcionais são marcadas `- [ ]* <id>`; tarefa obrigatória nunca depende de opcional e tarefa `[x]` nunca depende de antecessor obrigatório pendente.
- **Gate 3:** validador imprime `SPEC VALID` e o usuário aprova explicitamente o plano.

## 4. Implement

- Nunca delegue tarefa marcada com `- _Executor: humano_` ao `implementer`: ao alcançar um nó humano pendente, pause imediatamente no estado `WAITING_HUMAN`, instrua o usuário sobre a ação necessária e retome somente após `[x]`.
- Delegue ao `implementer` em `Model="flash"` uma tarefa por vez, em ordem, com as dependências concluídas e o caminho absoluto da worktree. O par TDD **Red -> Green** de cada tarefa (escreve o teste -> vê falhar -> implementa -> roda `verify --fast` verde) ocorre inteiro dentro do mesmo turno do `implementer` antes de encerrar.
- Se `verify --fast` falhar 1 vez no modelo leve, escale a 2ª tentativa para `Model="inherit"` (`pro`) levando o erro do sensor; na 2ª falha consecutiva da mesma abordagem, pare pelo ciclo anti-loop, registre em `progress.md` e mude a estratégia ou pergunte ao usuário.
- Entre tarefas: `python scripts/harness/verify.py --fast` verde antes de seguir (sem kit local, os testes e lint rápidos do projeto).
- Ao fim de cada tarefa, marque-a como `[x]` em `tasks.md`, atualize o bloco ativo de `progress.md` (paginação: mantenha o estado atual enxuto no topo) e faça `git commit` na branch de feature após `verify --fast` verde.
- Após a última tarefa: `python scripts/harness/verify.py` completo, `git diff --stat` relido e skill `review` com o `code-reviewer` em contexto novo, mais `security-auditor` se a mudança tocar autenticação, rede, entrada externa, segredos, permissões ou o harness.
- **Gate 4:** `verify` completo verde, `VEREDITO: PASS` do revisor independente e pedido explícito de permissão ao usuário antes de abrir o PR.

## Sync Ledger Unificado (`same-repo` e `cross-repo`)

Quando uma spec longa for dividida em ondas (`wave` N -> `wave` N+1 no mesmo repositório) ou coordenar repositórios pares (`cross-repo`), mantenha o estado efêmero fora do Git usando `/data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py` (`plugin/scripts/spec_sync.py`):

1. **Inicializar e atualizar a onda N (`same-repo`):** execute `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py init --correlation-id <id> --mode same-repo --participant wave-<N> --role wave --repo <slug> --repo-path <abs> --branch <branch> --wave <N> --feature <feature>` e, ao concluir a onda com `verify` verde, registre `update --status WAVE_READY --verify-passed true` (ou `WAVE_DONE`).
2. **Despachar a onda N+1:** execute `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py dispatch --correlation-id <id> --target-repo <slug>` para gerar o payload estruturado de despacho (`--transport openbot`, ação `openbot.start_task`) da próxima onda.
3. **Aguardar em background (zero tokens):** na sessão coordenadora, rode `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py watch --correlation-id <id> --until WAVE_DONE --timeout 1800` em background com `NotificationTimeoutSeconds` explícito. No modo hookless OpenBot, execute o watcher com `--timeout` explícito (sem hook `Stop` local) e valide os gates via `verify.py` e `.github/workflows/harness-verify.yml`.
4. **Validar paridade e retomada:** antes de avançar ou abrir PR, valide `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py parity --correlation-id <id> --target-wave <N+1>` (`PARITY VALID`). Se a sessão coordenadora encerrar ou o watcher expirar, gere a instrução determinística de retomada com `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py resume-hint --correlation-id <id>`.
5. **Fluxo `cross-repo` com `spec.meta.json`:** passe `--spec-meta specs/<feature>/spec.meta.json` em `init`/`update`/`dispatch` e `--contract-digest jcs-sha256-v1:<64-hex>` quando não houver `.schema.json` (detalhes completos em `../cross-repo-handoff/SKILL.md`).

## Memória de Progresso

`specs/<feature>/progress.md` é a memória entre sessões (modelo em `resources/progress.md`). Registre estado e decisões, nunca logs. Atualize ao fim de cada fase e antes de compactar o contexto; ao retomar, leia-o primeiro, junto com a spec.

## Contrato de Saída

- `requirements.md`, `design.md`, `tasks.md` e `progress.md` em `specs/<feature>/`.
- Saída real do validador em cada gate e registro da aprovação do usuário em `progress.md`.
- Saída real do `verify` completo.
- Relatório do revisor independente com `VEREDITO: PASS`.

## Checklist

- [ ] Gates 1, 2 e 3 com `SPEC VALID` e aprovação explícita do usuário
- [ ] Cada critério de aceite rastreável até um teste
- [ ] `verify --fast` verde entre tarefas e `verify` completo verde no fim
- [ ] Nenhum arquivo fora do escopo e nenhum gate afrouxado
- [ ] Revisão feita em contexto independente do autor

## Orquestração OpenBot (`start_task`, `git worktree` e `run_workflow`)

- **Tópico obrigatório (Tier 2):** para gerentes de repositório que editam código, é obrigatório abrir e conduzir esta spec em novo tópico dedicado via `openbot.start_task` (`start_task`, em *Threads*), mantendo o `Main chat` limpo na `main` para consultas, triagem, **Tier 0** e `git pull --ff-only` (em **Tier 1**, `openbot.start_task` é recomendado para worktree dedicada ou múltiplas rodadas). Revisores e consultores somente leitura não criam worktrees nem abrem specs de implementação.
- **1 tópico por spec inteira:** conduza `Specify -> Design -> Tasks -> Implement` na mesma thread (nunca um tópico por fase), pausando nos Gates 1–3 na própria thread (retomada pela resposta na thread ou `openbot.message_task`) e persistindo o estado em `specs/<feature>/progress.md`.
- **Contrato de `brief` autossuficiente:** como a thread não vê o `Main chat`, o `brief` inicial DEVE conter: repositório e caminho absoluto da `git worktree` exclusiva (`../wt-<repo>-<slug>` ou `../wt-<feature>`, nunca checkout principal/`main`); Tier (`Tier 2`), slug kebab-case e branch alvo; objetivo, escopo e decisões/restrições combinadas no `Main chat`; e instrução explícita para conduzir os gates na própria thread e devolver resumo final enxuto ao concluir.
- **Guarda de paralelismo e memória:** mantenha `1 Gerente por repositório` e no máximo **1 tópico editando código por repositório por vez** (ou commite antes de encerrar o turno para evitar colisão no evento `stop` da ponte de hooks); atualize `MANAGER_MEMORY.md` apenas no fechamento da spec/PR.
- **Commits e PR:** commits por tarefa concluída e push em branch de feature são livres; para abrir PR ao fim da demanda, execute `pr_via_rest_api.py --request-approval`, marque `PR_PENDING_APPROVAL` via `workflows/spec_dag_runner.py mark-pr` e aguarde aprovação explícita.
- **Ondas DAG Nível 2:** acione `run_workflow` executando `workflows/spec_dag_runner.py` (`python workflows/spec_dag_runner.py --tasks specs/<feature>/tasks.md --feature <feature>`), que coordena `dag_runner.py` e persiste estado e vereditos vinculados a `commit_sha` nas tabelas SQLite `harness_tasks` e `harness_verdicts`.
