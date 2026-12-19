---
name: json-schema-cross-repo
description: "Fluxo produtor-consumidor com JSON Schema Draft 2020-12 entre repositórios independentes: produtor estrito com FormatChecker RFC 3339, consumidor tolerante forward-compatible sem eval/Ajv no bundle de navegador (CSP script-src 'self') e sidecars .sha256."
---

# JSON Schema Cross-Repo (Draft 2020-12)

Use esta skill ao definir, evoluir ou validar contratos JSON Schema compartilhados entre repositórios produtores e consumidores sem acoplamento de runtime.

## 1. Produtor Estrito (`contracts/`)

- Declare `$schema: "https://json-schema.org/draft/2020-12/schema"`, `$id` estável e `title` em cada arquivo `contracts/<nome>.v<N>.schema.json`.
- Aplique `additionalProperties: false` em todos os objetos do contrato do produtor para impedir vazamento silencioso de campos não documentados.
- **Validação explícita de `format: "date-time"` em Python:** o `jsonschema` ignora formatos por padrão; instancie `Draft202012Validator(schema, format_checker=FormatChecker())` (ou validador RFC 3339 dedicado) na suíte do produtor para rejeitar datas inválidas.
- **Matriz obrigatória de testes do produtor:**
  1. `Draft202012Validator.check_schema(schema)` no próprio esquema.
  2. Validação positiva de todos os arquivos em `contracts/examples/*.json`.
  3. Validação negativa parametrizada em `contracts/fixtures/invalid/*.json`, garantindo ao menos uma fixture inválida por invariante crítico.

## 2. Consumidor Tolerante e Paridade CSP (`script-src 'self'`)

- O consumidor adota parsing *forward-compatible*: aceita campos aditivos desconhecidos emitidos por versões mais novas do produtor sem quebrar o runtime.
- **Teste *witness* (testemunha) de tolerância:** crie um caso de teste provando que um payload com propriedade extra desconhecida falha na validação estrita do schema do produtor (`Ajv2020`), mas é aceito pelo parser de runtime do consumidor.
- **Isolamento do `Ajv2020`:** mantenha `ajv` (`ajv/dist/2020`) e `ajv-formats` exclusivamente em `devDependencies` e nos testes em Node. Adicione uma varredura estática sobre `src/` (excluindo testes) proibindo qualquer importação de `ajv`, pois compiladores dinâmicos baseados em `new Function()` violam CSP `script-src 'self'` sem `'unsafe-eval'`.

## 3. Sincronismo Offline via Sidecars `.sha256`

- No repositório produtor, gere ou atualize os sidecars normalizados em LF com:
  `python harness/packs/api-contracts/scripts/check_contract_hashes.py --write`
- No consumidor e no produtor, o gate rápido `contract-hashes` verifica que todos os contratos sob `contracts/` e os declarados em `[ecosystem].contracts` no `harness.toml` estão sincronizados com seus `.sha256`.
- **Proibido hash SHA-256 *hardcoded* em testes consumidores:** leia dinamicamente o arquivo sidecar `.sha256` em disco ao comparar o digest calculado sobre o esquema, evitando hashes literais desatualizados nos testes.
- **Containers de produção:** quando o serviço carregar ou validar contratos em runtime, garanta que o `Dockerfile` inclua `COPY` de `contracts/*.schema.json` (e dos respectivos `.sha256` se checados na inicialização).
