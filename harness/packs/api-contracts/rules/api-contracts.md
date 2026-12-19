---
trigger: glob
globs: "contracts/**, schemas/**, **/openapi*.json, **/openapi*.yaml"
---

# Contratos de API e Esquemas Cross-Repo

Diretrizes aplicadas quando o trabalho toca contratos em `contracts/`, `schemas/` ou especificações OpenAPI.

## Simetria Produtor Estrito vs. Consumidor Tolerante

1. **Produtor Estrito:**
   - Todo esquema JSON Schema Draft 2020-12 do produtor declara `$schema`, `$id` e `additionalProperties: false` nos objetos de contrato.
   - Campos `format: "date-time"` exigem validação explícita com `FormatChecker` (RFC 3339) no Python `jsonschema`, pois a validação padrão ignora `format` sem checker configurado.
   - Mantenha exemplos positivos em `contracts/examples/` e fixtures negativas em `contracts/fixtures/invalid/` (ao menos um caso inválido por invariante crítico).
2. **Consumidor Tolerante e Paridade CSP (`script-src 'self'`):**
   - O consumidor aceita campos aditivos desconhecidos (evolução *forward-compatible* sem quebrar em propriedades novas do produtor).
   - Validadores com compilação dinâmica de código (como `Ajv2020` / `ajv-formats`) ficam restritos a testes em Node e nunca entram no bundle de produção do navegador, preservando CSP `script-src 'self'` sem `'unsafe-eval'`.
3. **OpenAPI Contract-First:**
   - Exporte `openapi.json` de forma determinística e offline (`sort_keys=True`, sem banco ativo) e regenere tipos TypeScript (`openapi-typescript --read-write-markers`) com gate de zero *drift* no CI.

## Integridade Offline com Sidecars `.sha256`

- Todo arquivo `*.schema.json` em `contracts/` deve possuir um sidecar irmão `.sha256` gerado no produtor com `python harness/packs/api-contracts/scripts/check_contract_hashes.py --write`.
- O cálculo de digest normaliza quebras de linha para LF (`\n`), garantindo paridade determinística entre Windows e Linux.
- **Proibido hash SHA-256 *hardcoded* em testes consumidores:** leia o digest dinamicamente do sidecar `.sha256` em disco ao validar contratos no consumidor, sem duplicar strings hexadecimais literais no código de teste.
- **Empacotamento em containers de produção:** inclua `contracts/*.schema.json` (e os sidecars `.sha256` quando verificados em runtime) nas instruções `COPY` do `Dockerfile` para evitar ausência de esquema após o build.
- Consulte as skills `json-schema-cross-repo`, `openapi-contract-first` e `cross-repo-handoff` para fluxos completos e orçamento de contexto multi-repositório.
