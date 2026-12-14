---
name: postgres-ci-integration
description: "Integração real com PostgreSQL, pgvector e Alembic em CI: container pgvector:pg17 em tmpfs (fsync=off), mascaramento ::add-mask::, ciclo completo Alembic (check, downgrade -1, limite VARCHAR(32)), ON DELETE SET NULL seletivo PG 15+, lease fencing em Outbox, SKIP LOCKED com asyncio.Event e branches efêmeros Neon."
---

# Integração Real PostgreSQL, pgvector e Alembic em CI

Use esta skill em backends Python com PostgreSQL, Alembic, `asyncpg`/`psycopg` e `pgvector` para eliminar falsos positivos de mocks em memória.

## 1. Separação em 3 Raias e Container Efêmero em `tmpfs`

- Mantenha a suíte unitária 100% offline no gate rápido (`addopts = "-m 'not integration_db'"`) e isole testes reais de banco com `@pytest.mark.integration_db` em um job dedicado de CI.
- Suba `pgvector/pgvector:pg17@sha256:<digest>` fixado por digest imutável com armazenamento efêmero em RAM:
  - `--tmpfs /var/lib/postgresql/data:rw --shm-size=1g`
  - `-c fsync=off -c synchronous_commit=off -c full_page_writes=off`
- Gere a senha efêmera em runtime (`openssl rand -hex 24`) e mascare imediatamente com `::add-mask::` antes de exportar `DATABASE_URL` para `GITHUB_ENV`. Aguarde prontidão com `pg_isready` antes de rodar migrações.

## 2. Gate Completo do Alembic e Idempotência de Seed

Execute em sequência obrigatória no job `integration_db`:
1. Verifique `len(heads) == 1` (proibido múltiplos heads divergentes).
2. `alembic upgrade head`
3. `alembic check` (zero *drift* entre `MetaData` do ORM e o esquema real).
4. `alembic downgrade -1` (ou `base`) seguido de `alembic upgrade head` para provar reversibilidade.
5. **Limite `VARCHAR(32)`:** mantenha `len(revision) <= 32` para não estourar `alembic_version.version_num`.
6. Execute o script de *seed* **duas vezes consecutivas** para comprovar idempotência.

## 3. Integridade Multi-Tenant, Outbox Lease Fencing e `pgvector`

- **PostgreSQL 15+ `ON DELETE SET NULL (<coluna>)`:** em chaves estrangeiras compostas multi-tenant, preserve `tenant_id NOT NULL` ao anular apenas a coluna opcional de referência:
  `FOREIGN KEY (tenant_id, entidade_id) REFERENCES entidade (tenant_id, id) ON DELETE SET NULL (entidade_id)`
  Crie índices compostos em todas as FKs usadas em filtros e deleções para evitar *table locks* em cascata.
- **Lease fencing atômico em filas Transactional Outbox:** finalize itens apenas se o lease ainda pertencer ao worker:
  `UPDATE outbox SET status = 'done', updated_at = NOW() WHERE id = :id AND locked_by = :worker_id AND status = 'processing' RETURNING id`
  Se `rowcount == 0`, aborte o processamento e lance erro de lease expirado.
- **Concorrência determinística sem `sleep`:** teste `SELECT ... FOR UPDATE SKIP LOCKED` com duas sessões assíncronas reais coordenadas por `asyncio.Event` e execute consultas vetoriais `pgvector` reais (HNSW / distância cosseno) em vez de simular vetores em Python.

## 4. Staging Condicional no Neon

- Acione ambientes efêmeros apenas em deploy de staging ou PRs com label `needs-neon-branch`.
- Crie o branch via `neonctl branches create --expires-at <RFC3339 +4h>` (mitigando falhas de limpeza automática da action `create-branch-action`) e mascare todas as URIs com `::add-mask::`.
- Execute migrações pela URI direta e os testes da aplicação pela URI `-pooler` (PgBouncer em *transaction mode* com cache de *prepared statements* desativado).
