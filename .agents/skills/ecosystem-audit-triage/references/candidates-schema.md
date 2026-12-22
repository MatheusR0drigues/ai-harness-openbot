# Contrato JSON de `audit-candidates.json` (`schema_version = "1.0"`)

O manifesto `audit-candidates.json` conecta a fase de triagem (`ecosystem-audit-triage`) à fase de planejamento e entrega (`ecosystem-delivery-orchestrator`) através do subcomando `/data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/ecosystem_ops.py batch-plan`.

## 1. Guardas Estruturais e Limites

- **Localização:** gravar fora do histórico versionado do Git (ex.: diretório temporário do workspace/sessão), nunca versionando dados brutos de issues externas ou PII.
- **Tamanho máximo:** estritamente `<= 262144` bytes (256 KiB).
- **Proibições de sistema de arquivos:** o arquivo não pode ser symlink; caminhos em `touched_files` não podem conter `..`, separador `\`, prefixo `/` ou letra de drive (`C:`).

## 2. Campos Obrigatórios

### Raiz do Documento

| Campo | Tipo | Regra / Valor |
| :--- | :--- | :--- |
| `schema_version` | `string` | Obrigatório, valor exato `"1.0"` |
| `ecosystem` | `string` | Identificador legível do ecossistema (ex.: `"plataforma-pedidos"`) |
| `generated_by` | `string` | `"ecosystem-audit-triage"` |
| `candidates` | `array<object>` | Lista não vazia das candidatas aprovadas ou triadas |

### Cada Objeto em `candidates`

| Campo | Tipo | Regra / Contrato com `batch-plan` |
| :--- | :--- | :--- |
| `id` | `string` | Identificador único no manifesto (ex.: `"cand-api-42"`) |
| `repo` | `string` | Slug `owner/repo` válido (`^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$`) |
| `issue_number` | `integer` | Número da issue (`>= 1`; `0` apenas se achado local sem issue associada) |
| `issue_url` | `string` | URL HTTPS da issue ou referência verificável |
| `severity` | `string` | Um de `"P0"`, `"P1"`, `"P2"`, `"P3"` |
| `axis` | `string` | Eixo principal (`"security"`, `"finops"`, `"reliability"`, `"contracts"`, `"dx"`) |
| `batch` | `string` | Exclusivamente `"code"` (Lote 1) ou `"iac"` (Lote 2) |
| `touched_files` | `array<string>` | Lista de caminhos relativos POSIX tocados pela mudança (usada para detectar *hotspots* e forçar serialização *single-writer*) |
| `cross_repo_deps` | `array<string>` | Lista de `id`s ou slugs `repo` presentes no manifesto que devem concluir antes (grafo acíclico — ciclos falham com código `1`) |
| `rollout_notes` | `string` | Notas objetivas de rollout, pré-requisitos de contrato ou verificações pré-merge (sem PII nem segredos) |

## 3. Exemplo Válido (`schema_version = "1.0"`)

```json
{
  "schema_version": "1.0",
  "ecosystem": "exemplo-platform",
  "generated_by": "ecosystem-audit-triage",
  "candidates": [
    {
      "id": "cand-api-42",
      "repo": "org/service-api",
      "issue_number": 42,
      "issue_url": "https://github.com/org/service-api/issues/42",
      "severity": "P1",
      "axis": "security",
      "batch": "code",
      "touched_files": ["src/auth/session.py", "tests/test_session.py"],
      "cross_repo_deps": [],
      "rollout_notes": "Publicar ajuste de sessão antes da política IAM no repo IaC."
    },
    {
      "id": "cand-iac-17",
      "repo": "org/platform-iac",
      "issue_number": 17,
      "issue_url": "https://github.com/org/platform-iac/issues/17",
      "severity": "P1",
      "axis": "finops",
      "batch": "iac",
      "touched_files": ["infra/iam.tf"],
      "cross_repo_deps": ["cand-api-42"],
      "rollout_notes": "Executar terraform plan e aguardar Gate Humano 2 antes de apply."
    }
  ]
}
```

## 4. Validação Imediata antes do Gate Humano 1

Antes de solicitar aprovação no Gate Humano 1, valide o manifesto em modo somente leitura:

```bash
python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/ecosystem_ops.py batch-plan --manifest <caminho-audit-candidates.json> --json
```

Se `batch-plan` retornar código `1` (ciclo em `cross_repo_deps`, campo ausente ou caminho inválido em `touched_files`), corrija o manifesto antes de avançar para a entrega.
