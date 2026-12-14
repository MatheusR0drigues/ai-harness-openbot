---
name: openapi-contract-first
description: "Fluxo OpenAPI 3.1 contract-first entre backend Python e frontend TypeScript: exportação determinística offline com sort_keys=True, geração tipada com openapi-typescript --read-write-markers, gate de zero drift em CI, cliente openapi-fetch e mocks openapi-msw."
---

# OpenAPI 3.1 Contract-First

Use esta skill quando uma API HTTP Python (como FastAPI) publica um contrato OpenAPI 3.1 consumido por clientes ou BFFs em TypeScript.

## 1. Exportação Determinística Offline no Produtor

- Exporte a árvore OpenAPI diretamente da definição em memória sem subir banco de dados, rede ou variáveis de segredo de produção:
  ```python
  spec = create_app().openapi()
  rendered = json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
  ```
- Fixe `sort_keys=True` e quebra de linha final LF (`\n`) para eliminar ruído de diff entre sistemas operacionais.

## 2. Geração Tipada e Gate de Zero Drift

- Gere os tipos TypeScript no consumidor ou BFF com marcadores explícitos de leitura/escrita:
  `npx openapi-typescript contracts/openapi.json -o src/generated/schema.d.ts --read-write-markers`
- **Gate de zero drift no CI:** regenere o `openapi.json` e o `schema.d.ts` em memória ou diretório temporário durante o CI e falhe caso haja qualquer divergência em relação aos arquivos versionados no repositório.

## 3. Cliente Tipado e Mocks Aderentes ao Contrato

- Na fronteira HTTP/BFF, consuma a API via `openapi-fetch` usando os tipos gerados em `schema.d.ts`, evitando interfaces manuais duplicadas.
- Nos testes de UI e integração, utilize `openapi-msw` acoplado ao mesmo `paths` de `schema.d.ts` para impedir *mock drift* entre o comportamento simulado nos testes e o contrato real da API.
