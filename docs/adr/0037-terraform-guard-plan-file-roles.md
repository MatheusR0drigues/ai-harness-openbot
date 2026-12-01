# ADR-0037: Papel de Arquivos de Plano Binário e Exigência de Pipe em `show -json` no `terraform_guard.py`

- Date: 2026-12-01
- Status: Accepted

## Context

Após o merge do ADR-0036 (`pack` opcional `terraform`), a adoção em um repositório de infraestrutura revelou uma incoerência no hook `PreToolUse` (`harness/packs/terraform/scripts/terraform_guard.py`):

1. A checagem específica de `terraform show -json` permitia canalização para um filtro sanitizador (`terraform show -json tfplan | ./plan-summary.sh`), coberta em `tests/harness/test_terraform_pack.py`.
2. Entretanto, a varredura genérica de tokens bloqueava qualquer comando de shell que mencionasse arquivos `*.tfplan` — inclusive `terraform plan -out=plan.tfplan`, `terraform show -json plan.tfplan | plan-summary.sh` e `rm plan.tfplan`.
3. Em contrapartida, arquivos de plano nomeados `tfplan` sem extensão passavam tanto em ferramentas de leitura direta (`Read`/`read_file`) quanto em comandos arbitrários de shell (`cat tfplan`, `strings tfplan`), além de `terraform show -json` sem pipe conseguir despejar o JSON completo (com atributos `sensitive`) diretamente no `stdout`.

## Decision

Refinar `harness/packs/terraform/scripts/terraform_guard.py` para avaliar arquivos de plano binário pelo **papel no comando** e fechar as brechas de exposição:

1. **Separação de classes de caminho:**
   - Estritamente proibidos em qualquer ferramenta de arquivo ou shell: `*.tfstate`, `*.tfstate.*`, `*.tfvars`, `*.tfvars.json` e `plan.json` (mantendo `*.tfvars.example` permitido).
   - Arquivos de plano binário (`*.tfplan` e nome exato `tfplan`): sempre bloqueados em ferramentas de arquivo (`Read`, `Write`, `Edit`, `read_file`, etc.) e em comandos genéricos de shell (`cat`, `cp`, `strings`, redirecionamento `>`, etc.).
2. **Papéis permitidos em shell para `*.tfplan` / `tfplan`:**
   - `terraform|tofu plan ... -out=<plano>` (ou `-out <plano>`), exigindo nome literal `*.tfplan` ou `tfplan` (bloqueia `-out=myplan.bin`) e sem redirecionamento para arquivo real (permitindo `> /dev/null`);
   - `terraform|tofu show <plano>` (saída humana mascarada, sem redirecionamento para arquivo);
   - `terraform|tofu show -json <plano> | <filtro>` (obrigando pipe downstream para script sanitizador e bloqueando redirecionamentos `>`/`>>`/`>|`/`&>`/`&>>`/`<>`, escritores `tee`/`Tee-Object`/`Out-File`/`Set-Content`/`Add-Content`/`sc`/`ac`/`Export-Clixml`/`dd`, comandos passthrough/extratores como `cat`/`head`/`jq`/`base64`/`curl`, subshells/agrupamentos e shells inline no downstream);
   - remoção para limpeza (`rm`, `del`, `erase`, `remove-item`) sem redirecionamento de arquivo nem prefixos de wrapper referenciando o arquivo de plano.
3. **Bloqueio de evasões de caminho e de `show -json` sem pipe:** `terraform|tofu show -json` (com ou sem argumento de arquivo) passa a exigir pipe sanitizador, e a detecção de caminhos sensíveis normaliza aspas embutidas (`'tf'plan`), escapes POSIX (`tf\plan`) e globs (`plan.tfpla?`, `tfpla[n]`) para impedir exposição de valores sensíveis (`LLM02`).
4. **Alinhamento da regra e testes:** atualizar `harness/packs/terraform/rules/terraform.md` e expandir `tests/harness/test_terraform_pack.py` para ambos os dialetos (Antigravity e Claude Code) cobrindo `plan.tfplan` e `tfplan`.

## Consequences

- Repositórios adotantes podem executar o fluxo seguro `plan -out=plan.tfplan` → `show -json plan.tfplan | <sanitizador>` → `rm plan.tfplan` sem renomear arquivos nem desativar o pack `terraform`.
- A brecha de leitura direta de `tfplan` sem extensão e o despejo direto de `terraform show -json` sem pipe ficam bloqueados em runtime.
- Nenhuma dependência externa é adicionada; o guard permanece `stdlib-only` e dual-dialect.
