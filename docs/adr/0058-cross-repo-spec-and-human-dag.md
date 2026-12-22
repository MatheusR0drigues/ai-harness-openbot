# ADR-0058: Specs Cross-Repo, Selagem JCS em Dois Tempos, Risk Tier Fail-Closed e Nós Humanos no DAG

- Status: Accepted
- Date: 2026-12-21

## Contexto

O `ai-harness` já dispunha de validação single-repo (`scripts/harness/validate_spec.py`), configuração inicial `[ecosystem]` (`scripts/harness/config.py`), verificação de sidecars `.sha256` (`scripts/harness/doctor.py`), coordenação efêmera via `plugin/scripts/spec_sync.py` e execução de ondas no OpenBot (`tools/_openbot_templates.py`). Contudo, faltavam mecanismos determinísticos e `stdlib-only` para:

1. Suportar topologias multi-repositório reais além de produtor-consumidor linear (ecossistemas híbridos com `control_repo` fino opcional, fluxos bidirecionais com rollback, contratos semânticos de estado sem `.schema.json` e rollout `fanout_1_to_n` em estágios `canary`/`rollout`).
2. Desacoplar a revisão pré-merge de um contrato do SHA mutável da branch de desenvolvimento, garantindo ao mesmo tempo âncoras imutáveis no pós-merge e detecção de conflito concorrente sobre base obsoleta.
3. Reduzir atrito burocrático apenas em consumidores confinados e ondas pós-canário reversíveis sem jamais abrir mão de `## Segurança`, `verify`, auditoria independente (`code-reviewer` + `security-auditor`) ou aprovação humana de PR.
4. Isolar ações exclusivas de pessoas no DAG de `tasks.md` (como atualização de `harness/baseline.json`, selagem pós-merge ou aprovações externas), bloqueando avanço fora de sincronia e evitando que o runner consuma retentativas anti-loop tentando delegar tarefas humanas a agentes.

## Decisão

1. **Topologia Híbrida Flexível e Modo Federado por Aresta em `[ecosystem]` (`D1`):**
   - Ampliar `scripts/harness/config.py` (`ECOSYSTEM_ROLES = ("producer", "consumer", "peer", "hybrid")`) com as chaves opcionais `control_repo`, `owned_edges`, `consumed_edges`, `communicates_with` e `conformance_profiles`, mantendo 100% de retrocompatibilidade com `[ecosystem]` legado.
   - Rejeitar identificadores fora de kebab-case, chaves desconhecidas, interseção entre `owned_edges` e `consumed_edges` e ausência de `role` quando novas chaves estiverem presentes, permitindo ciclos apenas em `communicates_with`.

2. **Separação Estrita entre Verdade Durável (Git + `validate_spec.py`) e Runtime Efêmero (`spec_sync.py`) (`D2`, `D9`):**
   - Concentrar toda validação de esquemas (`xrepo-spec-meta-v1`, `xrepo-lock-v1`), canonicalização JCS, geração/validação de `handoff-*.md`, `.spec-lock.json`, índice `docs/context/ecosystem-contracts.md` e classificação `--risk-tier` no Git + `scripts/harness/validate_spec.py` (espelhado byte-idêntico em `plugin/scripts/validate_spec.py`).
   - Manter `plugin/scripts/spec_sync.py` enxuto sem lógica JCS ou `--risk-tier`, adicionando apenas `--spec-meta`, `--contract-digest` e `--touched-edge` sobre o esquema v1 retrocompatível do Sync Ledger e preservando os marcadores `# === PLATFORM_TRANSPORT_BEGIN/END ===` exigidos pelos exportadores.

3. **Digest Canônico `jcs-sha256-v1` e Selagem em Dois Tempos (`D3`, `D4`, `D8`):**
   - Implementar canonicalização JSON determinística `stdlib-only` (`load_json_strict` rejeitando chaves duplicadas e `NaN`/`Infinity`; `canonicalize_jcs` com ordenação UTF-16BE e LF) produzindo `jcs-sha256-v1:<64-hex>`.
   - **Tempo 1 (Pré-review / Branch):** validar `spec.meta.json` (`api_data`, `bidirectional`, `semantic_state`, `fanout_1_to_n`) e gerar/validar `handoff-*.md` via `--emit-handoff` sem depender do SHA da branch, impondo teto `<= 1500` tokens pela fórmula fechada `estimate_tokens(text) = max((len(norm) + 3) // 4, math.ceil(len(norm.split()) * 1.35))` e bloqueando caminhos absolutos locais, segredos e marcação EchoLeak.
   - **Tempo 2 (Pós-merge / Imutável):** gravar `.spec-lock.json` (`sealed_stage = "post_merge"`) via `--seal-lock`, rejeitando âncoras mutáveis (`main`, `master`, `latest`, `HEAD`) e conflito `stale base_contract_digest`; validar `.spec-lock.json` também em `scripts/harness/doctor.py` por helper dedicado `_verify_spec_lock_file` sem alterar o bloco de imports exigido por `tools/export_openbot.py`.

4. **Classificador `--risk-tier` Estritamente *Fail-Closed* (`D5`):**
   - `validate_spec.py --risk-tier <spec-dir> [--json]` retorna `TIER_2_HITL` por padrão sempre que faltar metadado, `role != "consumer"`, `wave_stage == "canary"` ou falhar qualquer uma das 5 pré-condições simultâneas (`P1..P5`, incluindo bloqueio de caminhos sensíveis e migrações destrutivas).
   - Mesmo em `TIER_1_HOTL`, colapsam-se apenas pausas intermediárias de Specify/Design/Tasks; `## Segurança`, `SPEC VALID`, `verify`, revisão independente (`code-reviewer` + `security-auditor`) e o Gate Humano de PR continuam obrigatórios.

5. **Nós Humanos Explícitos (`- _Executor: humano_`), Guarda de Sincronia e Pausa `WAITING_HUMAN` (`D6`, `D7`):**
   - Adicionar `Task.executor` (`"human"` para `- _Executor: humano_` / `- _Executor: human_`; `"agent"` caso contrário) em `validate_spec.py`, bloqueando com `SPEC INVALID` valores desconhecidos e qualquer tarefa `[x]` que dependa direta ou transitivamente de antecessor obrigatório pendente (inclusive nó humano pendente), preservando fixtures legados (`valid-ptbr`).
   - Reforçar em `plugin/skills/spec-driven/SKILL.md`, `plugin/skills/spec-driven/resources/tasks.md`, `plugin/skills/spec-driven/resources/progress.md` (`Handoff Origem` e `Spec Par`, `<= 45` linhas), `plugin/skills/cross-repo-handoff/SKILL.md`, `plugin/agents/planner.md`, `plugin/agents/implementer.md` e `plugin/agents/code-reviewer.md` a atomicidade de nós e a proibição de delegar nó humano ao `implementer`.
   - Em `tools/_openbot_templates.py` (`DAG_RUNNER_PY` / `SPEC_DAG_RUNNER_PY`), pausar ondas com nó `executor == "human"` sem invocar `execute_fn`/`verify_fn`, devolvendo `DagRunReport(status="WAITING_HUMAN", blocked=True)` (`attempt=0`) e exit code dedicado `3` sem acionar o contador anti-loop.

6. **Governança, Exportadores e Baseline (`D10`):**
   - Manter `scripts/harness/cli.py` intocado ([ADR-0009](0009-lock-the-bootstrap-root.md)) e `[project] dependencies = []` (`stdlib-only`).
   - Preservar compatibilidade total de `tools/export_claude.py` e `tools/export_openbot.py` e sincronizar o release `0.14.0`.
   - Planejar a atualização de `harness/baseline.json` ([ADR-0014](0014-tamper-detection-baseline.md)) exclusivamente como nó `- _Executor: humano_` (`check_tamper.py --update`), nunca por agente.

## Consequências

- Specs multi-repositório e multi-onda passam a operar com contrato canônico verificável offline (`jcs-sha256-v1`), controle otimista de concorrência (`stale base_contract_digest`), handoffs enxutos seguros (`<= 1500` tokens) e redução segura de atrito em consumidores confinados (`TIER_1_HOTL`).
- Nós humanos no DAG garantem parada limpa em `WAITING_HUMAN` (`exit 3` no OpenBot) e impedem conclusão aparente de tarefas dependentes enquanto etapas humanas obrigatórias não forem executadas.
- Os arquivos de plugin e documentação permanecem abaixo do limite de `24000` bytes e compatíveis com os transpilers para Claude Code e OpenBot.
