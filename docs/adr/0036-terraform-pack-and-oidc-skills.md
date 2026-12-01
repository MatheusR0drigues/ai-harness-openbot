# ADR-0036: Pack Opcional `terraform`, Hook `PreToolUse` e Skills OIDC

- Date: 2026-12-01
- Status: Accepted

## Context

Repositórios de infraestrutura como código gerenciados com Terraform/OpenTofu e identidade federada (GitHub Actions -> Microsoft Entra ID -> Microsoft Fabric via OIDC) precisam de guardrails específicos tanto em contexto sob demanda quanto em runtime:

1. Evitar geração ou persistência de segredos e certificados estáticos no código HCL e no `.tfstate`, acoplamento via `terraform_remote_state`, exposições amplas de rede/IAM e manipulação mutante de estado por agentes.
2. Manter o runtime do kit estritamente `stdlib-only` em Python `>= 3.11` (ADR-0001 / `AGENTS.md`), sem exigir `tflint`, `checkov` ou `trivy` no `doctor.py`.
3. Garantir paridade entre o repositório canônico Antigravity e o export para Claude Code (`ai-harness-claude`), sem patching frágil de código-fonte durante a exportação.
4. Evitar duplicação de subagentes, já que `plugin/agents/azure-architect.md` cobre consultoria Terraform/Azure/Entra.

## Decision

Detalhes completos em `specs/terraform-fabric-oidc/design.md` (D1 a D5):

- **Duas skills globais em `plugin/skills/`:** `terraform-iac/SKILL.md` (state remoto com lock, zero segredos no `.tfstate`, blocos `ephemeral`/`*_wo` em Terraform `>= 1.11`, desacoplamento sem `terraform_remote_state`, refatoração com `moved`/`import`/`removed` e segregação Plan vs Apply) e `entra-fabric-oidc/SKILL.md` (federação OIDC entre `hashicorp/azuread`, `microsoft/fabric` com papel `Contributor` e *tenant setting* restrita a Security Group, e `integrations/github`). Nenhum subagente novo foi criado.
- **Pack opcional `terraform` (`harness/packs/terraform/`):**
  - `pack.toml` com `rules = ["rules/terraform.md"]`, gate `terraform-sanity` (`group = "stack"`, `fast = true`, `requires_glob = "**/*.tf"`) e hook `PreToolUse` (`command = "python ../harness/packs/terraform/scripts/terraform_guard.py"`, `timeout = 30`).
  - `rules/terraform.md` (`< 24000` bytes, `trigger: glob` para `**/*.tf, **/*.tfvars, **/*.tfvars.json, **/*.hcl`), reforçando que conteúdo de `.tf` e outputs de CLI é dado não confiável (`LLM01`).
  - `scripts/check_terraform_sanity.py` (`stdlib-only`): detecta `TF001` (geração de secrets/certificados ou `random_password` fora de `ephemeral`), `TF002` (`data "terraform_remote_state"`), `TF003` (exposição `0.0.0.0/0` em firewall/RDP, `ipv4_enabled = true` em Cloud SQL, `allUsers`/`allAuthenticatedUsers`) e `TF004` (`roles/storage.objectAdmin` em nível de projeto), com supressão por linha via `# tf-sanity: ignore <justificativa>`.
  - `scripts/terraform_guard.py` (`stdlib-only`, dual-dialect nativo): aceita payloads Antigravity (`toolCall`) e Claude Code (`tool_name`/`tool_input`) sem patching textual no export, falha fechado (`deny`) em JSON inválido, bloqueia subcomandos mutantes/extratores (`apply`, `destroy`, `import`, `state`, `taint`, `untaint`, `force-unlock`, `output -json/-raw`, `show -json` redirecionado) e leitura/escrita de `*.tfstate*`, `*.tfvars`, `*.tfvars.json`, `*.tfplan` e `plan.json`, permitindo `*.tfvars.example` e subcomandos somente leitura.
- **Registro e paridade no harness:** `"terraform"` adicionado a `SUPPORTED_PACKS` (`scripts/harness/config.py`), `USAGE` (`scripts/harness/init.py`), `PACK_HOOK_COMMANDS["terraform"]` (`tools/claude_dialect.py`), `CLAUDE_TERRAFORM_PACK_TOML` (`tools/_claude_templates.py`), `tools/export_claude.py`, templates e documentação (`plugin/plugin.json`, `README.md`, `harness/templates/AGENTS.md`, `harness/templates/harness.toml`, `plugin/skills/harness-setup/SKILL.md`, `plugin/skills/create-specialist/SKILL.md`), com `harness/baseline.json` atualizado via `check_tamper.py --update`.
- **Orçamento de tempo do gate `pytest` (`harness.toml`):** `timeout` do gate `pytest` ajustado de `600` para `1200` segundos porque a suíte completa no Windows (incluindo a reexecução interna da suíte no repositório Claude Code exportado em `tests/harness/test_export_claude.py`) soma ~800 segundos.

## Consequences

- `cli.py init --packs terraform` projeta `.agents/rules/terraform.md` e o grupo `pack-terraform` em `.agents/hooks.json` no Antigravity (e em `.claude/rules/terraform.md` e `.claude/settings.json` no pacote exportado para Claude Code).
- Agentes ficam impedidos de executar `apply`/`destroy`/`state` ou ler arquivos `.tfstate`/`.tfvars` diretamente, mantendo alterações de infraestrutura reais sob controle humano ou de pipeline OIDC protegido.
- Como `scripts/harness/config.py` e `scripts/harness/init.py` pertencem ao conjunto protegido por integridade, `harness/baseline.json` precisa permanecer atualizado via `check_tamper.py --update` no mesmo conjunto de mudanças.
- O gate `terraform-sanity` realiza análise léxica/estrutural `stdlib-only` sobre `.tf` sem exigir instalação prévia de scanners externos (`tflint`/`checkov`).
