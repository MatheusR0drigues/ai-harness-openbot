---
name: entra-fabric-oidc
description: "Provisionamento de identidade federada sem segredos entre GitHub Actions, Microsoft Entra ID (hashicorp/azuread) e Microsoft Fabric (microsoft/fabric) via OIDC, além de ambientes e rulesets com integrations/github. Use ao configurar autenticação OIDC, Service Principals sem chaves estáticas e governança de acesso em workspaces Fabric."
---

# Identidade Federada: GitHub Actions + Entra ID + Microsoft Fabric

Padrão de provisionamento declarativo sem segredos estáticos entre GitHub Actions, Microsoft Entra ID e Microsoft Fabric usando federação OIDC.

> Use apenas placeholders genéricos como `<org>/<repo>`, `<env>` e `<workspace-id>` nos exemplos; nunca versione IDs reais de tenant, organização ou workspace no código de referência.

## 1. Microsoft Entra ID (`hashicorp/azuread`)

1. **App Registration e Service Principal sem segredos:**
   - Declare `azuread_application` com `sign_in_audience = "AzureADMyOrg"`.
   - **Zero secrets e zero certificados:** nunca crie `azuread_application_password`, `azuread_service_principal_password`, `azuread_application_certificate` ou `azuread_service_principal_certificate`.
   - Crie `azuread_service_principal` associado ao `client_id` da aplicação.
2. **Credencial Federada (OIDC):**
   - Use `azuread_application_federated_identity_credential` para cada ambiente autorizado:
     - `issuer = "https://token.actions.githubusercontent.com"`
     - `audiences = ["api://AzureADTokenExchange"]`
     - `subject` estritamente vinculado ao `environment` do GitHub (ex.: `repo:<org>/<repo>:environment:<env>`), evitando subjects genéricos de organização inteira.
3. **Security Group de governança:**
   - Crie `azuread_group` com `security_enabled = true` e adicione o Service Principal como membro (`azuread_group_member`), centralizando a autorização de APIs em grupo em vez de concessões avulsas.

## 2. Microsoft Fabric (`microsoft/fabric`)

- **Menor privilégio em workspaces:** associe a identidade federada ao workspace via `fabric_workspace_role_assignment` utilizando o menor papel necessário para o pipeline — padrão **`Contributor`** (evite `Admin` para pipelines automatizados).
- **Tenant setting manual obrigatória:** quando a configuração de tenant não estiver disponível ou gerenciável pelo provider `microsoft/fabric`, documente explicitamente a etapa manual no portal de administração do Fabric para habilitar *Service principals can call Fabric public APIs* restrita exclusivamente ao Security Group criado no Entra ID (nunca habilitada para toda a organização).

## 3. GitHub Governança e Ambientes (`integrations/github`)

- **Ambientes com restrição de branch (`github_repository_environment`):**
  - Configure `deployment_branch_policy` com `protected_branches = false` e `custom_branch_policies = true` restrito explicitamente à branch `main` (via `github_repository_environment_deployment_policy`), garantindo que o token OIDC do ambiente de deploy só seja emitido na `main`.
- **Variáveis sem segredos (`github_actions_environment_variable`):**
  - Armazene identificadores públicos de federação (`AZURE_CLIENT_ID`, `AZURE_TENANT_ID`) em `github_actions_environment_variable`, sem criar `secrets` com credenciais estáticas.
- **Rulesets diferenciados (`github_repository_ruleset`):**
  - Para a branch protegida principal (`main`): exija Pull Request revisado, *status checks* obrigatórios e bloqueie push direto ou force-push.
  - Para branch dedicada de estado/artefato automatizado (quando aplicável ao fluxo do repositório): permita push direto exclusivamente pelo ator autorizado via `GITHUB_TOKEN` (bypass explícito restrito), mantendo proteção contra exclusão e force-push.
- **Padronização de labels (`github_issue_label`):**
  - Gerencie labels operacionais e de automação declarativamente via `github_issue_label` para manter consistência entre repositórios.
