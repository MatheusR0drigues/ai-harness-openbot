# ADR-0033: Comando do Kit Claude Ancorado em `${CLAUDE_PROJECT_DIR}`

- Date: 2026-11-28
- Status: Accepted

## Context

O kit Claude gravava em `.claude/settings.json` o comando relativo `python scripts/harness/cli.py hook <evento> --agent claude`. A adoção no `databricks-etl` (pedido K-03) registrou dois problemas:

1. O hook dependia do diretório de trabalho da sessão: sem o arquivo no diretório corrente, o `PreToolUse` falha fechado e bloqueia toda ferramenta (ASI02).
2. Um `scripts/harness/cli.py` plantado no diretório corrente rodaria no lugar do verdadeiro (ASI03, execução de código por hook).

Os handlers de terceiros do mesmo arquivo já usam `"${CLAUDE_PROJECT_DIR}"`. Detalhes e alternativas em `specs/claude-hook-project-dir/design.md` (D1 a D5).

## Decision

- **D1, comando do kit:** `python "${CLAUDE_PROJECT_DIR}/scripts/harness/cli.py" hook <evento> --agent claude`, com `<evento>` em `pre`, `post`, `session-start` ou `stop`. Forma shell, com o caminho entre aspas duplas, como a documentação do Claude Code recomenda para o placeholder. A forma exec (`command` mais `args`) foi descartada: no Windows exige um `command` executável real e mudaria o modelo de handler do dialeto e do sensor.
- **D2, reconhecimento do legado:** `tools/claude_dialect.py` mantém `LEGACY_KIT_COMMANDS`, uma tabela literal com os quatro comandos relativos, usada só para reconhecer e remover entradas antigas, nunca para gerá-las. Com ela, o comando legado é Entrada do kit: `init` sem `--force` sai com `conflict` (código `1`, nada gravado) e `init --force` troca o handler legado pelo atual na posição da ADR-0022, preservando os handlers de terceiros e a ordem deles. Sem a tabela, o legado viraria terceiro e o evento ficaria com duas chamadas ao CLI.
- **D3, sem prazo de remoção da tabela legada:** o custo é de quatro strings e os repositórios podem demorar a rodar `init --force`. Removê-la exige nova ADR.
- **D4, sensor:** o `check_structure.py` exportado aceita só o comando do kit (`HARNESS_COMMAND`). Aspas duplas são permitidas apenas quando o comando inteiro casa com ele; qualquer outra forma com aspas reprova, citando o comando esperado. O comando legado reprova com `harness call must be exactly ...; run \`python scripts/harness/cli.py init --force\` to migrate`. Um caminho que começa com `${CLAUDE_PROJECT_DIR}/` é resolvido contra a raiz do repositório e reprova com `does not exist` se o arquivo faltar. A regra D16 da ADR-0022 (uma chamada ao CLI por evento) continua valendo: comando atual mais legado no mesmo evento reprova.
- **D5, worktree documentado, não tratado em código:** resolver a raiz pelo `cwd` do payload exigiria alterar `scripts/harness/cli.py` (ADR-0009). O `docs/agent-setup.md` exportado registra que `${CLAUDE_PROJECT_DIR}` é a raiz do projeto onde a sessão começou, que uma sessão que entra num worktree depois de iniciada continua executando o `cli.py` e a raiz do checkout onde começou, e que o valor para uma sessão iniciada já dentro do worktree não é documentado pelo Claude Code. A seção indica como conferir o valor sem editar o `.claude/settings.json` do repositório, com um hook temporário no `~/.claude/settings.json` do usuário, decisão do humano a remover depois.
- **ADR-0004 inalterada:** a regra de comandos sem aspas duplas vale só para o Antigravity (`.agents/hooks.json`, `CWD = .agents/`) e não se aplica ao comando do kit Claude.

## Consequences

- O hook deixa de depender do diretório de trabalho e de um `cli.py` plantado no diretório corrente.
- Repositórios com o kit anterior migram com `python scripts/harness/cli.py init --force`. Até lá, o `check_structure.py` do kit antigo (já instalado) continua aceitando o comando relativo; o novo reprova o legado com a dica de migração.
- Em sessão que entra num worktree depois de iniciada, as guardas avaliam caminhos relativos contra a raiz do checkout inicial. Risco aceito e documentado (D5), sem mudança de código.
- Não verificado: o valor de `${CLAUDE_PROJECT_DIR}` numa sessão iniciada dentro do worktree.
- O comportamento do `python` no `PATH` do Windows (alias da Microsoft Store) é o mesmo de antes e fica fora de escopo.
- **Alterações na ADR-0022:** (a) a definição de `KIT_COMMANDS` no Claude passa ao comando com `${CLAUDE_PROJECT_DIR}`, e entradas com o comando relativo antigo (`LEGACY_KIT_COMMANDS`, tabela literal só de reconhecimento) também contam como Entradas do kit; (b) a D17 (comandos que chamam o CLI sem aspas duplas) deixa de valer para o Claude: aspas duplas são aceitas só na forma exata do comando do kit. As demais decisões da ADR-0022 (D16, merge por `strip_kit`/`insert_kit`, `conflict` sem `--force`) seguem valendo.
- **Normalização de espaços:** o reconhecimento de Entrada do kit e a checagem do sensor aparam só espaços ASCII e comparam com espaços literais únicos. `str.strip()` e `\s` aceitariam NBSP, `\x0b`, `\x1f`, `\r`, `\n` e `\t`, que o shell não separa; o comando executaria outra coisa (exit `127`, que o `PreToolUse` trata como não bloqueante). Variantes assim não são Entradas do kit e o `check_structure.py` reprova qualquer comando que chame o CLI com caractere de controle ou espaço não ASCII.
- Risco aceito: comando do kit editado à mão para `python3` não é reconhecido como Entrada do kit. O `init --force` pode então deixar duas chamadas ao CLI no evento, o que o `check_structure.py` reporta (regra D16).
- Risco aceito, não verificado: se a chave `env` do `.claude/settings.json` pode sobrescrever `CLAUDE_PROJECT_DIR` para os hooks. Esse arquivo é do humano (`privileged_config`), então a alteração dele passa por revisão humana.
- Nenhum arquivo protegido do Antigravity muda. O espelho `ai-harness-claude` recebe a mudança pela sincronização (ADR-0017), e a execução de `init --force` no `databricks-etl` é do humano depois do merge.
