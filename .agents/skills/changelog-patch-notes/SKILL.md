---
name: changelog-patch-notes
description: "Gera e valida CHANGELOG.md (Keep a Changelog 1.1.0 + SemVer 2.0.0) e Patch Notes factuais orientados a produto a partir de diffs reais do Git, separando entregas visíveis ao usuário (máximo 3) de refatorações internas (held_back). Use ao fechar releases, preparar notas de versão ou roteiros de patch note em vídeo."
---

# CHANGELOG e Patch Notes Factuais (`changelog-patch-notes`)

Transforma alterações reais de código (`git diff` e `git log`) em histórico versionado auditável e notas de lançamento claras, sem despejar commits crus nem expor detalhes internos sensíveis.

## 1. Padrão `CHANGELOG.md` (Keep a Changelog 1.1.0 + SemVer 2.0.0)

- Cabeçalho obrigatório na linha 1: `# Changelog`.
- Seções de versão em ordem cronológica decrescente:
  - `## [Unreleased]` (ou `## [Não lançado]`) para itens ainda não lançados;
  - `## [X.Y.Z] - YYYY-MM-DD` (data ISO 8601 estrita).
- Subseções permitidas:
  - **EN:** `Added`, `Changed`, `Deprecated`, `Removed`, `Fixed`, `Security`.
  - **PT-BR:** `Adicionado`, `Alterado`, `Descontinuado`, `Obsoleto`, `Removido`, `Corrigido`, `Segurança`.
- **Regras de SemVer:**
  - `MAJOR` (`X.0.0`): mudança incompatível em API, esquema ou contrato público (`BREAKING CHANGE`).
  - `MINOR` (`0.Y.0`): nova funcionalidade retrocompatível.
  - `PATCH` (`0.0.Z`): correção de defeito ou endurecimento retrocompatível.
- Nunca deixe uma seção `## [X.Y.Z]` vazia e nunca duplique números de versão.
- Mantenha a versão do topo do `CHANGELOG.md` sincronizada com todos os manifestos do projeto e incremente a versão antes do merge sempre que houver `feat`, novo pack/skill/agente (`MINOR`), `fix` de produto ou atualização de Patch Notes (`PATCH`), conforme exigido pelos gates `changelog-sanity` e `version-bump`.

## 2. Patch Notes Factuais ("Carimbo de Produto, não Espetáculo")

Ao gerar Patch Notes para usuários finais a partir de `git diff <base>..HEAD` e `git log --oneline <base>..HEAD`:

1. **Triagem Factual (`user_facing` vs. `held_back`):**
   - Leia os arquivos realmente alterados (código de UI/API/CLI e testes), nunca apenas mensagens de commit.
   - Selecione no **máximo `3` entregas visíveis ao usuário** (`user_facing`), priorizando impacto prático no fluxo do usuário.
   - Mantenha refatorações internas, ajustes de CI, lint e débito técnico em uma lista separada **`held_back`** (não incluída nas notas de produto).
2. **Os 3 Pilares Obrigatórios:**
   - **Verdade:** descreva apenas comportamentos existentes no código e pré-requisitos reais (ex.: plano, permissão ou flag necessária) ao lado do benefício.
   - **Acesso:** indique onde o usuário encontra a novidade na interface ou CLI.
   - **Privacidade:** zero PII real, zero IDs internos de cliente, zero tokens ou URLs privadas em exemplos.
3. **Formato Enxuto por Entrega:**
   - Título curto (`<= 6` palavras) + 1 frase objetiva de benefício + pré-requisito (quando houver).

## 3. Composição com Vídeo Patch Note (Opcional)

- Quando a entrega exigir vídeo curto de atualização (`25–45 s`), passe o manifesto factual (`3` entregas `user_facing` + rota da entrega demonstrável em UI) para a skill `product-video-tutorial` (**Modo B — Patch Note**), preservando a separação estrita de `held_back`.
- Oriente a composição visual com vinhetas animadas nativas em **HTML/CSS/SVG** (sem novas dependências externas), cartões com *stagger* de `4–6` frames (`60–100 ms`) entre título e benefício e resumo em **Bento Grid** ou **Simplified UI (SUI)** destacando as no máximo `3` entregas `user_facing`.
