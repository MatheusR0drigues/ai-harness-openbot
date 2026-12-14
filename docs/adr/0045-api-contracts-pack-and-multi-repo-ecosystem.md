# ADR-0045: Pack `api-contracts`, Manifesto `[ecosystem]` e Skills Multi-Repositório

Status: Accepted  
Date: 2026-12-13

## Contexto

Após a estabilização dos sensores na v0.5.1 ([ADR-0044](0044-determinism-scope-and-firebase-bff-session.md)), a operação real em repositórios produtores e consumidores independentes evidenciou cinco necessidades recorrentes:

1. Verificar offline, no gate rápido (`verify.py --fast`), que esquemas JSON Schema Draft 2020-12 compartilhados não divergiram entre produtor e consumidor, sem acoplar os repositórios em runtime nem exigir dependências externas no harness.
2. Codificar a assimetria entre produtor estrito (`additionalProperties: false`, `FormatChecker` RFC 3339 `date-time`, exemplos positivos e fixtures inválidas) e consumidor tolerante (*forward-compatible*, sem `Ajv2020` no bundle de navegador sob `script-src 'self'`).
3. Evitar *Context Rot* e quebra de *Prefix Caching* em sessões agênticas multi-repositório através de um mapa frio compacto e um Handoff Brief extrativo com orçamento fixo de tokens.
4. Capturar padrões validados em CI para PostgreSQL/`pgvector`/Alembic/Outbox e Playwright de borda (`bypassCSP: false`, `page.clock`, `APIRequestContext`, `@smoke`).
5. Declarar opcionalmente a topologia multi-repositório (`[ecosystem]`) em `harness.toml` sem tocar na superfície congelada `scripts/harness/cli.py` ([ADR-0009](0009-lock-the-bootstrap-root.md)).

## Decisão

1. **Novo pack `api-contracts` (`14` packs no catálogo):**
   - Adiciona `harness/packs/api-contracts/` com regra escopada `trigger: glob` (`rules/api-contracts.md`), skills `json-schema-cross-repo`, `openapi-contract-first` e `cross-repo-handoff`, e gate rápido `contract-hashes` (`scripts/check_contract_hashes.py`, `stdlib-only` + `check_secrets`).
   - O cálculo de SHA-256 normaliza CRLF/CR para LF (`\n`) e recusa symlinks, travessia de caminho (`..`) e escritas fora de `contracts/` ou sem ancestral `.git`.
2. **Tabela opcional `[ecosystem]` em `harness.toml`:**
   - `scripts/harness/config.py` expõe `EcosystemSettings` (`name`, `role`, `peers`, `contracts`) com validação estrita de identificadores *kebab-case* e caminhos POSIX relativos sob `contracts/` ou `schemas/`.
   - `scripts/harness/doctor.py` executa `check_ecosystem` somente quando `cfg.ecosystem.role` está preenchido, preservando a lista exata de checks em repositórios monolíticos.
3. **5 novas skills sob demanda (`36` -> `41` skills) e enriquecimento de `pipeline-ci-cd`:**
   - Constelação `api-contracts`: `json-schema-cross-repo`, `openapi-contract-first`, `cross-repo-handoff` (mapa frio `<= 1024` tokens e Handoff Brief `<= 1500` tokens).
   - Standalone: `postgres-ci-integration` e `playwright-edge-synthetic`.
   - `pipeline-ci-cd`: orquestração cross-repo com GitHub App tokens e canários zero-tráfego.

## Consequências

- **Zero impacto no Core Bundle (`always_on`):** continuam `4` regras, `5` agentes e `6` skills no núcleo sempre carregado.
- **Runtime 100% local e `stdlib-only`:** nenhuma chamada de rede ou clonagem Git é adicionada ao kit local ([ADR-0012](0012-no-ci-propagation-no-app-no-locks.md)).
- **Paridade entre variantes:** `export_claude.py` e `export_openbot.py` permanecem sincronizados com a versão `0.6.0`, `14` packs e `41` skills.
