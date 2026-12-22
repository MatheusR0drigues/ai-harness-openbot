# Instalação em 1 Prompt com Agente (`INSTALL_WITH_AGENT.md`)

Este guia permite configurar o `ai-harness-openbot` (modo **hookless / CI-first**) com **1 único prompt**.

## Prompt Pronto para Copiar e Colar

```text
Instale e configure o ai-harness neste repositório a partir de /data/OpenBot/Shared/ai-harness-openbot (alvo: <caminho-do-alvo>):
1. Rode `python /data/OpenBot/Shared/ai-harness-openbot/scripts/harness/cli.py init --recommend --target <caminho-do-alvo> --json` para recomendar `--profile`, `--packs` e `--skills`.
2. Mostre o resumo recomendado e peça minha confirmação antes de gravar.
3. Após aprovação, simule com `--dry-run` e execute `python /data/OpenBot/Shared/ai-harness-openbot/scripts/harness/cli.py init --target <caminho-do-alvo> --profile <1|2|3> --packs <lista> --skills <lista>`.
4. Siga `plugin/skills/harness-setup/SKILL.md` para preencher as camadas Quente, Morna e Fria e valide com `python .harness/runtime/doctor.py` e `python .harness/runtime/verify.py`.
```

## Fluxo Determinístico

1. Inspecione o alvo com `/data/OpenBot/Shared/ai-harness-openbot/scripts/harness/cli.py init --recommend --target <repo> --json`.
2. Consulte os `3` perfis, `15` packs e `49` skills em [docs/CATALOG.md](docs/CATALOG.md) e simule com `--dry-run`.
3. Aplique `cli.py init` (use `--sync-config` apenas para atualizar `[project].profile`, `[packs].enabled` e `[skills].enabled` em um `.harness/config.toml` existente preservando comentários).
4. Especialize `AGENTS.md`, `.agents/rules/{product,tech,structure}.md` e `.github/workflows/harness-verify.yml`, validando com `python .harness/runtime/doctor.py` e `python .harness/runtime/verify.py`.
