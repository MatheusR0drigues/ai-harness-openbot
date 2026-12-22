# Matriz de Severidade (`P0`–`P3`) e Calibração FinOps

Use esta referência para classificar achados e issues coletados por `/data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/ecosystem_ops.py` de forma consistente, auditável e proporcional ao porte real do ecossistema.

## 1. Matriz de Severidade (`P0` a `P3`)

| Nível | Critério de Risco / Impacto | Segurança / Confiabilidade | Impacto FinOps / Custo | Ação Recomendada |
| :--- | :--- | :--- | :--- | :--- |
| **`P0` (Crítico)** | Risco imediato de comprometimento, indisponibilidade total ou vazamento ativo | Exposição pública não autenticada, vazamento de segredo/PII (`LLM02`), injeção explorável (`LLM01`/`LLM05`), falha de isolamento multi-tenant | Loop descontrolado de API/compute/LLM (`LLM10`), runner ou recurso sem teto gerando gasto exponencial | Correção imediata no ciclo atual; bloqueia novos rollouts até mitigação |
| **`P1` (Alto)** | Quebra funcional relevante, drift de contrato cross-repo ou desperdício financeiro material | Quebra de compatibilidade producer-consumer, falha de autenticação/autorização, drift em CI/CD ou Terraform state divergente | Desperdício recorrente alto de compute, runners CI (`ubuntu-24.04` sem path filter/cache), storage ou NAT/egress desnecessário | Prioritário no lote atual (`code` ou `iac`), com teste de regressão e revisão independente |
| **`P2` (Médio)** | Degradação moderada, dívida técnica com impacto mensurável ou otimização segura | Cobertura de testes insuficiente em borda não crítica, timeouts ausentes em caminho secundário, alertas ruidosos | Otimização incremental de SKU, retenção de artefatos/logs ou consolidação de workflows | Planejar no próximo lote coordenado quando não houver bloqueador `P0`/`P1` |
| **`P3` (Baixo)** | Melhoria cosmética, ergonomia ou refatoração sem risco operacional imediato | Ajustes de nomenclatura, documentação complementar ou higiene menor sem impacto de segurança | Economia marginal de centavos ou limpeza pontual de recursos ociosos antigos | Agrupar oportunisticamente ou manter em backlog triado |

## 2. Calibração por Porte do Ecossistema

Evite superdimensionar recomendações ignorando o perfil operacional do ambiente:

| Porte do Ambiente | Características Típicas | Foco de Calibração `P0`–`P3` |
| :--- | :--- | :--- |
| **Free Tier / Scale-to-Zero** | Ambientes pessoais, MVPs, workloads serverless com escala a zero e cotas gratuitas (ex.: GitHub Actions free minutes, Cloud Run min-instances=0) | Evitar custos fixos ocultos (NAT Gateway, IPs estáticos ociosos, bancos sempre ligados); priorizar `P1` qualquer recurso que quebre o regime gratuito sem aprovação |
| **Standard (Produção Moderada)** | APIs/BFFs e pipelines regulares com SLA comercial e orçamento mensal previsível | Equilibrar confiabilidade (`P0`/`P1` em disponibilidade e contratos) com higiene de CI/CD, cache e dimensionamento correto de instâncias |
| **High-Throughput** | Alto volume de requisições, múltiplos consumidores simultâneos e pipelines contínuos | Priorizar backpressure, limites de concorrência (`LLM10`), eliminação de egress cruzado entre regiões e proteção contra *cache stampede* |

## 3. Critérios FinOps e Segurança Obrigatórios

- **FinOps verificável:** sempre estime ou aponte o vetor concreto de custo (runner minutes em CI, egress/transferência, instâncias ociosas, retenção excessiva de logs/artefatos, chamadas redundantes a APIs pagas), sem inventar cifras não observadas.
- **Segurança (`OWASP LLM/ASI`):** classifique como `P0` ou `P1` qualquer vetor de `LLM01`/`ASI01` (conteúdo externo sem fronteira), `LLM02` (exposição de segredos/PII ou EchoLeak), `ASI02`/`ASI03` (ação destrutiva ou mutação cloud sem aprovação humana).
- **Evidência computacional obrigatória:** nenhuma candidata recebe `P0`–`P3` por suposição; cite o caminho `arquivo:linha`, a saída de `gh-issues`/`git-parity` ou o recurso declarativo observado.
