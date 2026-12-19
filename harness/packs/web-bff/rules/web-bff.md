---
trigger: model_decision
description: "Fronteira Backend-for-Frontend (BFF), sessões OAuth 2.1/OIDC com cookies __Host-, proteção CSRF e monólito modular."
---

# Fronteira BFF, Sessões Web e Monólito Modular

Diretrizes aplicáveis a backends web que atendem SPAs/interfaces e mediam autenticação OAuth/OIDC e limites de domínio. Para detalhamento operacional, consulte as skills `modular-monolith-bff` e `auth-bff-oauth`.

## Padrão BFF (Backend-for-Frontend) e OAuth 2.1 / OIDC

- Conduza o fluxo **OAuth 2.1 / OIDC (Authorization Code com PKCE `S256`, `state` e `nonce`)** exclusivamente no servidor **BFF**, mantendo `access_token`, `refresh_token` e segredos de cliente fora do navegador.
- **Proibido armazenar JWT ou tokens de sessão em `localStorage` ou `sessionStorage`:** o navegador recebe apenas um identificador de sessão opaco em cookie protegido.
- Realize **rotação de sessão no login** e rotação de `refresh_token` no servidor com detecção de reuso (revogando a família de sessão em caso de replay).

## Contrato de Cookies e Proteção CSRF

- Todo cookie de sessão emitido pelo BFF usa prefixo **`__Host-`** (ex.: `__Host-session`) com `Path=/`, sem atributo `Domain`, e flags obrigatórias **`HttpOnly; Secure; SameSite=Lax`** (ou `SameSite=Strict` quando não houver redirecionamento externo na entrada).
- **Condição de contorno (Firebase Hosting):** quando o BFF operar atrás de rewrites de CDN do Firebase Hosting (que remove todos os cookies exceto `__session`), adote obrigatoriamente o nome exato **`__session`** mantendo semântica estrita *host-only* (`Path=/`, sem atributo `Domain`, `HttpOnly`, `Secure` e `SameSite=Lax`), acompanhado de `Cache-Control: private, no-store` em todas as respostas `/api/**` e validação *fail-closed* de `X-Forwarded-Host` contra `ALLOWED_PUBLIC_HOSTS` e `PUBLIC_ORIGIN` fixo no backend.
- Toda rota de mutação (`POST`, `PUT`, `PATCH`, `DELETE`) autenticada por cookie exige proteção **CSRF** (validação estrita de `Origin`/`Referer`, cabeçalho customizado ou token anti-CSRF sincronizado na sessão) e CORS sem curinga (`*`) quando `credentials: true` estiver ativo.
- **Teste de inventário de rotas (`app.routes`):** mantenha um teste determinístico percorrendo `app.routes` (ou registro equivalente de rotas) para garantir que toda rota de mutação fora de uma *allowlist* explícita (callback OIDC / endpoints públicos) aplique verificação CSRF e que as rotas OIDC preservem o contrato `__Host-` (ou `__session` *host-only* sob rewrite do Firebase Hosting).

## Fronteiras de Monólito Modular

- Organize o backend por **módulos de domínio** sem *joins* cruzados entre esquemas/tabelas internas de módulos distintos.
- Comunique módulos apenas por **fachadas públicas tipadas** (ou eventos via Outbox) e mantenha contratos explícitos entre BFF e interface web.
