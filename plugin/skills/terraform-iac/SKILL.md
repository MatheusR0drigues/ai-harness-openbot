---
name: terraform-iac
description: "Infraestrutura como Código segura com Terraform: state remoto com lock, .terraform.lock.hcl versionado, zero segredos no tfstate (OIDC/WIF, IAM Auth, ephemeral e *_wo em Terraform >= 1.11), desacoplamento sem terraform_remote_state, refatoração segura e segregação Plan vs Apply. Use ao projetar, revisar ou refatorar módulos e pipelines Terraform."
---

# Terraform / IaC Seguro e Auditável

Padrão para escrita, revisão e refatoração de código Terraform com foco em integridade do estado, ausência total de segredos em código ou `.tfstate`, desacoplamento entre repositórios e operação segura em CI/CD.

## 1. Estado Remoto, Lock e Reprodutibilidade

- **State remoto obrigatório com locking:** armazene o estado em backend remoto versionado e criptografado (ex.: GCS com versionamento ou Azure Storage com blob versioning e lease/lock). Nunca versione `*.tfstate` ou `*.tfstate.*` no Git.
- **Lockfile de providers versionado:** mantenha `.terraform.lock.hcl` commitado no repositório para garantir hashes determinísticos entre execuções locais e pipelines de CI/CD.
- **Pinning explícito:** fixe `required_version` e restrições de versão de providers (`~>`) em `versions.tf` antes de adicionar recursos.

## 2. Zero Segredos no Código e no `.tfstate`

- **Proibido gerar ou persistir segredos no state:** nunca declare recursos ou blocos que gravam senhas, chaves privadas ou tokens no `.tfstate` (ex.: `azuread_application_password`, `azuread_service_principal_password`, `azuread_application_certificate`, `azuread_service_principal_certificate`, chaves de acesso estáticas ou `random_password` persistido em recurso padrão).
- **Preferência por identidade federada e curta duração:** autentique pipelines e workloads via **OIDC / Workload Identity Federation (WIF)** ou **IAM Auth** em vez de credenciais estáticas.
- **Atributos efêmeros e write-only (Terraform `>= 1.11`):** quando um recurso inevitavelmente exigir valor sensível na criação (como senha inicial de banco administrado sem suporte exclusivo a IAM Auth), utilize blocos `ephemeral` combinados com atributos write-only (`*_wo`, como `password_wo`) para impedir que o segredo seja gravado no `.tfstate` ou no plano salvo.

## 3. Desacoplamento Cross-Repo

- **Proibido `data "terraform_remote_state"`:** leitura direta de estado de outro repositório acopla ciclos de vida, exige permissão ampla de leitura no bucket de state (que pode conter valores sensíveis) e quebra com mudanças internas de módulo.
- **Contratos explícitos na fronteira:** publique IDs e metadados não sensíveis via *data sources* nativos do provedor acompanhados de `lifecycle { postcondition }` para falhar cedo se a origem não existir, ou leia configurações versionadas via **Parameter Manager** / serviço equivalente de parâmetros.

## 4. Refatoração Segura e Proteção Stateful

- **Renomeação e movimentação:** use blocos declarativos `moved { from = ... to = ... }` em vez de `terraform state mv` manual.
- **Adoção de recursos existentes:** use blocos `import { to = ... id = ... }` para trazer infraestrutura existente ao controle declarativo sem recriação.
- **Desacoplamento sem destruição:** ao remover um recurso apenas do controle do Terraform mantendo-o ativo na nuvem, use blocos `removed` com `lifecycle { destroy = false }`.
- **Recursos stateful protegidos:** bancos de dados, buckets de estado, cofres e identidades críticas devem declarar `lifecycle { prevent_destroy = true }` para bloquear destruição acidental.

## 5. Segregação Plan vs Apply e Operação do Agente

- **Identidades distintas para Plan e Apply:** em CI/CD via OIDC/WIF, o workflow de PR executa `terraform plan` com identidade somente leitura (sem permissão de mutação), enquanto o `terraform apply` roda apenas na branch protegida após aprovação, com identidade de escrita vinculada ao ambiente autorizado.
- **Proibição de execução mutante pelo agente:** o agente pode executar apenas comandos de leitura/validação (`terraform fmt`, `terraform validate`, `terraform plan` sem gravação de segredos), nunca `apply`, `destroy`, `import`, `state`, `taint`, `untaint` ou `force-unlock`.
- **Proteção contra exposição em artefatos de plano:** nunca redirecione `terraform show -json` ou `terraform output -json`/`-raw` para arquivos persistidos ou logs expostos, pois o JSON do plano e os outputs podem conter atributos sensíveis antes da sanitização.

## 6. Checklist Operacional, Paridade e Formatação (Opt-in)

- **Imagens imutáveis com CD externo:** quando um pipeline externo atualizar a tag/digest de imagem em runtime, declare `lifecycle { ignore_changes = [...] }` no atributo correspondente para impedir *rollback* acidental no `apply`.
- **Paridade `modules/` ↔ `environments/` e projeto de cota:** mantenha assinaturas, versões e restrições consistentes entre `modules/*` e `environments/*`; quando o provedor exigir projeto de faturamento/cota explícito, configure `user_project_override` e `billing_project`.
- **Proibido publicar `tfplan.json` e *drift detection*:** nunca publique `tfplan.json` como artifact de CI ou log persistido. Agende *drift detection* periódica somente leitura com `terraform plan -detailed-exitcode` (código `2` sinaliza desvio real).
- **Gate opt-in `tf-format`:** para manter o pack padrão 100% `stdlib-only`, habilite a checagem de formatação (`terraform fmt -check -recursive`) no `harness.toml` do projeto quando a CLI estiver disponível:
  ```toml
  [[gates]]
  name = "tf-format"
  command = ["terraform", "fmt", "-check", "-recursive"]
  group = "stack"
  fast = true
  requires_glob = "**/*.tf"
  ```
