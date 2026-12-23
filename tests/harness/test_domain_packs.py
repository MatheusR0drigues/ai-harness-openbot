"""Testes unitarios para os packs de dominio data-engineering e bi-pbip."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import config
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_script(rel_path: str, module_name: str) -> ModuleType:
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


spark_mod = _load_script(
    "harness/packs/data-engineering/scripts/check_spark_antipatterns.py",
    "check_spark_antipatterns",
)
pbip_mod = _load_script(
    "harness/packs/bi-pbip/scripts/check_pbip_sanity.py",
    "check_pbip_sanity",
)
contract_hashes_mod = _load_script(
    "harness/packs/api-contracts/scripts/check_contract_hashes.py",
    "check_contract_hashes",
)


def test_spark_flags_to_pandas_and_collect_without_limit() -> None:
    code = (
        "rows = df.toPandas()\n"
        "items = spark.table('silver.orders').filter('active = true').collect()\n"
        "raw = orders_df.collect()\n"
    )
    findings = spark_mod.check_source(code, "job.py")
    assert len(findings) == 3
    assert ".toPandas()" in findings[0][1]
    assert ".collect()" in findings[1][1]
    assert ".collect()" in findings[2][1]


def test_spark_flags_python_udfs() -> None:
    code = (
        "from pyspark.sql.functions import udf\n"
        "@udf('string')\n"
        "def norm(x):\n"
        "    return x.strip()\n"
        "fn = udf(lambda v: v)\n"
        "spark.udf.register('norm_sql', lambda v: v)\n"
    )
    findings = spark_mod.check_source(code, "udfs.py")
    lines = [line for line, _ in findings]
    assert lines == [2, 5, 6]


def test_spark_allows_safe_patterns_and_marker() -> None:
    code = (
        "sample = df.filter('ok = true').limit(100).toPandas()\n"
        "head = spark.table('gold.kpi').limit(5).collect()\n"
        "local_items = collector.collect()\n"
        "@pandas_udf('double')\n"
        "def vec(s):\n"
        "    return s * 2\n"
        "approved = df.toPandas()  # spark-antipatterns: allow\n"
    )
    findings = spark_mod.check_source(code, "clean.py")
    assert findings == []


def test_spark_cli_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "src"
    src.mkdir()
    bad = src / "pipeline.py"
    bad.write_text("df.toPandas()\n", encoding="utf-8")

    assert spark_mod.main(["--root", str(tmp_path)]) == 1
    assert "[spark-antipatterns] src/pipeline.py:1:" in capsys.readouterr().err

    bad.write_text("df.limit(10).toPandas()\n", encoding="utf-8")
    assert spark_mod.main(["--root", str(tmp_path)]) == 0
    assert "SPARK ANTIPATTERNS CHECK PASSED" in capsys.readouterr().out


def test_pbip_flags_space_indentation_and_allows_tabs() -> None:
    bad_tmdl = "table Sales\n measure Total = SUM(Sales[Amount])\n"
    findings = pbip_mod.check_tmdl_text(bad_tmdl)
    assert len(findings) == 1
    assert findings[0][0] == 2

    allowed_tmdl = (
        "table Sales\n\tmeasure Total = 1\n\t\t // alinhamento\n"
        " measure X = 2 # pbip-sanity: allow\n"
    )
    assert pbip_mod.check_tmdl_text(allowed_tmdl) == []


def test_pbip_flags_pii_literals_only_in_filter_blocks() -> None:
    synthetic_email = "ana.silva" + "@exemplo.com"
    synthetic_cpf = "123.456.789" + "-01"
    report_json = (
        '{"config": "layout", "filters": [{"expression": "\''
        + synthetic_email
        + '\'"}], "visualFilter": {"Literal": {"Value": "'
        + synthetic_cpf
        + '"}}, "title": "'
        + synthetic_email
        + '"}'
    )
    findings = pbip_mod.check_report_json_text(report_json)
    assert len(findings) == 2
    assert "e-mail" in findings[0]
    assert "CPF" in findings[1]


def test_pbip_allows_marked_filters_and_flags_bad_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    synthetic_digits = "987654321" + "00"
    clean_visual = tmp_path / "visual.json"
    clean_visual.write_text(
        '{"filters": [{"note": "pbip-sanity: allow", "value": "' + synthetic_digits + '"}]}',
        encoding="utf-8",
    )
    model_tmdl = tmp_path / "model.tmdl"
    model_tmdl.write_text("model Model\n\tculture: pt-BR\n", encoding="utf-8")

    assert pbip_mod.main(["--root", str(tmp_path)]) == 0
    assert "PBIP SANITY CHECK PASSED" in capsys.readouterr().out

    bad_page = tmp_path / "page.json"
    bad_page.write_text("{invalido", encoding="utf-8")
    assert pbip_mod.main(["--root", str(tmp_path)]) == 1
    assert "page.json: JSON invalido" in capsys.readouterr().err


def test_domain_pack_rules_cover_required_directives() -> None:
    de_rule = (
        REPO_ROOT / "harness" / "packs" / "data-engineering" / "rules" / "data-engineering.md"
    ).read_text(encoding="utf-8")
    assert "count(entrada) == count(limpos) + count(quarentena)" in de_rule
    assert "IS DISTINCT FROM" in de_rule

    bi_rule = (REPO_ROOT / "harness" / "packs" / "bi-pbip" / "rules" / "bi-pbip.md").read_text(
        encoding="utf-8"
    )
    assert ".tmdl" in bi_rule
    assert '"filter"' in bi_rule

    api_rule = (
        REPO_ROOT / "harness" / "packs" / "api-contracts" / "rules" / "api-contracts.md"
    ).read_text(encoding="utf-8")
    assert "additionalProperties: false" in api_rule
    assert "FormatChecker" in api_rule
    assert "script-src 'self'" in api_rule
    assert ".sha256" in api_rule


def test_utf8_bom_handled_by_domain_pack_scripts(tmp_path: Path) -> None:
    py_file = tmp_path / "bom_job.py"
    py_file.write_text("\ufeffdf.toPandas()\n", encoding="utf-8")
    spark_findings = spark_mod.check_paths(tmp_path)
    assert len(spark_findings) == 1
    assert "bom_job.py:1:" in spark_findings[0]

    synthetic_email = "carlos" + "@exemplo.com"
    report_file = tmp_path / "report.json"
    report_file.write_text(
        '\ufeff{"filters": [{"value": "' + synthetic_email + '"}]}',
        encoding="utf-8",
    )
    pbip_findings = pbip_mod.check_paths(tmp_path)
    assert len(pbip_findings) == 1
    assert "e-mail" in pbip_findings[0]


def test_pbip_marker_scope_bookmark_json_and_root_containment(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    outside = tmp_path / "outside.tmdl"
    outside.write_text("table X\n  measure A = 1\n", encoding="utf-8")

    synthetic_email = "diana" + "@exemplo.com"
    report = root / "report.json"
    report.write_text(
        '{"note": "pbip-sanity: allow", "filterConfig": {"note": "pbip-sanity: allow",'
        ' "filters": [{"value": "' + synthetic_email + '"}]}}',
        encoding="utf-8",
    )
    bookmark = root / "sales.bookmark.json"
    bookmark.write_text(
        '{"filters": [{"value": "' + synthetic_email + '"}]}',
        encoding="utf-8",
    )

    findings = pbip_mod.check_paths(root)
    assert len(findings) == 2
    assert any(item.startswith("report.json:") for item in findings)
    assert any(item.startswith("sales.bookmark.json:") for item in findings)
    assert pbip_mod.check_paths(root, [outside]) == []


def test_bi_pbip_gate_runs_on_thin_pbir_without_tmdl(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pack = config.load_pack(REPO_ROOT, "bi-pbip")
    assert len(pack.gates) == 1
    assert pack.gates[0].requires_glob == ""

    synthetic_email = "eva" + "@exemplo.com"
    visual = tmp_path / "visual.json"
    visual.write_text('{"filters": [{"value": "' + synthetic_email + '"}]}', encoding="utf-8")

    assert pbip_mod.main(["--root", str(tmp_path)]) == 1
    assert "visual.json:" in capsys.readouterr().err


PACK_SCRIPTS = [
    pytest.param("data-engineering", "check_spark_antipatterns.py", id="spark-antipatterns"),
    pytest.param("bi-pbip", "check_pbip_sanity.py", id="pbip-sanity"),
    pytest.param("api-contracts", "check_contract_hashes.py", id="contract-hashes"),
]


@pytest.mark.parametrize(("pack", "script"), PACK_SCRIPTS)
def test_pack_scanner_fails_without_harness_runtime(tmp_path: Path, pack: str, script: str) -> None:
    target = tmp_path / "harness" / "packs" / pack / "scripts" / script
    target.parent.mkdir(parents=True)
    shutil.copyfile(REPO_ROOT / "harness" / "packs" / pack / "scripts" / script, target)

    result = subprocess.run(
        [sys.executable, "-B", str(target), "--root", str(tmp_path)],
        cwd=tmp_path,
        timeout=60,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "harness runtime not found (scripts/harness/check_secrets.py)" in (
        result.stdout + result.stderr
    )


PROJECTED_FINDINGS = [
    pytest.param(
        "data-engineering",
        "check_spark_antipatterns.py",
        "pkg/job.py",
        "rows = df.toPandas()\n",
        id="spark-antipatterns",
    ),
    pytest.param(
        "bi-pbip",
        "check_pbip_sanity.py",
        "Vendas.SemanticModel/definition/tables/t.tmdl",
        "table T\n measure Total = 1\n",
        id="pbip-sanity",
    ),
    pytest.param(
        "api-contracts",
        "check_contract_hashes.py",
        "contracts/sample.v1.schema.sha256",
        "0" * 64 + "  contracts/missing.schema.json\n",
        id="contract-hashes",
    ),
]


@pytest.mark.parametrize(("pack", "script", "rel", "content"), PROJECTED_FINDINGS)
def test_pack_scanner_runs_with_projected_harness_runtime(
    tmp_path: Path, pack: str, script: str, rel: str, content: str
) -> None:
    # Subprocess in an `init`-like layout: proves the pack resolves `<root>/scripts/harness` (D10).
    target = tmp_path / "harness" / "packs" / pack / "scripts" / script
    target.parent.mkdir(parents=True)
    shutil.copyfile(REPO_ROOT / "harness" / "packs" / pack / "scripts" / script, target)
    runtime = tmp_path / "scripts" / "harness"
    runtime.mkdir(parents=True)
    shutil.copyfile(
        REPO_ROOT / "scripts" / "harness" / "check_secrets.py", runtime / "check_secrets.py"
    )
    (tmp_path / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    for folder in ("", "ignored/"):
        finding = tmp_path / (folder + rel)
        finding.parent.mkdir(parents=True, exist_ok=True)
        finding.write_text(content, encoding="utf-8")
    git_argv = ["git", "-c", "core.fsmonitor=false", "-C", str(tmp_path)]
    subprocess.run([*git_argv, "init", "-q"], timeout=60, capture_output=True, check=True)
    subprocess.run([*git_argv, "add", "-A"], timeout=60, capture_output=True, check=True)

    result = subprocess.run(
        [sys.executable, "-B", str(target), "--root", str(tmp_path)],
        cwd=tmp_path,
        timeout=60,
        capture_output=True,
        text=True,
        check=False,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert rel in output
    assert "ignored/" not in output


SYNTHETIC_FILTER_EMAIL = "teste" + "@" + "exemplo.invalid"
BINARY_CASES = [
    pytest.param(spark_mod, "src/blob.py", b"rows = df.toPandas()\n", id="spark-antipatterns"),
    pytest.param(
        pbip_mod,
        "Vendas.Report/definition/visual.json",
        ('{"filters": [{"value": "' + SYNTHETIC_FILTER_EMAIL + '"}]}').encode(),
        id="pbip-sanity",
    ),
    pytest.param(
        contract_hashes_mod,
        "contracts/blob.sha256",
        b"not-a-valid-sha256-line\n",
        id="contract-hashes",
    ),
]


@pytest.mark.parametrize(("module", "rel", "offending"), BINARY_CASES)
def test_pack_binary_files_skipped(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    module: ModuleType,
    rel: str,
    offending: bytes,
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, capture_output=True, timeout=60)
    target = tmp_path / rel
    target.parent.mkdir(parents=True)
    target.write_bytes(b"\n" * 4096 + b"\x00\n" + offending)
    subprocess.run(["git", "add", rel], cwd=tmp_path, check=True, capture_output=True, timeout=60)

    code = module.main(["--root", str(tmp_path)])
    captured = capsys.readouterr()

    assert code == 0
    assert rel not in captured.out + captured.err


SYNTHETIC_CPF_DIGITS = "123" + "45678901"
PBIR_FIELD = {
    "Column": {
        "Expression": {"SourceRef": {"Entity": "Vendas"}},
        "Property": "Regiao",
    }
}


def _filter_block_report(filter_item: dict[str, object]) -> str:
    return json.dumps({"filterConfig": {"filters": [filter_item]}})


def _literal_filter_item(literal_value: str) -> dict[str, object]:
    return {
        "field": PBIR_FIELD,
        "type": "Categorical",
        "filter": {
            "Where": [{"Condition": {"In": {"Values": [[{"Literal": {"Value": literal_value}}]]}}}]
        },
    }


def test_pbip_hex_filter_name_not_cpf() -> None:
    hex_name = "a" + SYNTHETIC_CPF_DIGITS + "bcdef012"
    report = _filter_block_report({"name": hex_name, "field": PBIR_FIELD, "type": "Categorical"})

    assert pbip_mod.check_report_json_text(report) == []


@pytest.mark.parametrize("key", ["queryRef", "nativeQueryRef"])
def test_pbip_query_refs_not_cpf(key: str) -> None:
    report = _filter_block_report(
        {key: "Vendas.Coluna" + SYNTHETIC_CPF_DIGITS, "field": PBIR_FIELD, "type": "Categorical"}
    )

    assert pbip_mod.check_report_json_text(report) == []


def test_pbip_literal_digits_reported() -> None:
    report = _filter_block_report(_literal_filter_item("'" + SYNTHETIC_CPF_DIGITS + "'"))

    findings = pbip_mod.check_report_json_text(report)

    assert len(findings) == 1
    assert "CPF" in findings[0]


def test_pbip_literal_email_reported() -> None:
    report = _filter_block_report(_literal_filter_item("'" + SYNTHETIC_FILTER_EMAIL + "'"))

    findings = pbip_mod.check_report_json_text(report)

    assert len(findings) == 1
    assert "e-mail" in findings[0]


def test_pbip_name_outside_filter_block_reported() -> None:
    report = json.dumps({"filter": {"name": SYNTHETIC_CPF_DIGITS}})

    findings = pbip_mod.check_report_json_text(report)

    assert len(findings) == 1
    assert "CPF" in findings[0]


def test_pbip_cpf_regex_unchanged() -> None:
    assert pbip_mod.CPF_DIGITS_RE.pattern == r"(?<!\d)\d{11}(?!\d)"


def test_pbip_nested_object_under_query_ref_scanned() -> None:
    report = _filter_block_report(
        {"queryRef": {"x": SYNTHETIC_CPF_DIGITS}, "field": PBIR_FIELD, "type": "Categorical"}
    )

    findings = pbip_mod.check_report_json_text(report)

    assert len(findings) == 1
    assert "CPF" in findings[0]
    assert "filterConfig.filters[0].queryRef.x" in findings[0]


def test_pbip_pbir_schema_validation_and_root_object(tmp_path: Path) -> None:
    assert "raiz do JSON" in pbip_mod.check_report_json_text("[]")[0]

    bad_schema = pbip_mod.check_report_json_text(
        '{"$schema": "http://insecure.example/visualContainer.json"}',
        rel_path="R.Report/definition/pages/p1/visuals/v1/visual.json",
    )
    assert any("https://" in item for item in bad_schema)

    mismatch = pbip_mod.check_report_json_text(
        '{"$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/page/1.0.0/schema.json"}',
        rel_path="R.Report/definition/pages/p1/visuals/v1/visual.json",
    )
    assert any("inconsistente" in item for item in mismatch)

    missing_in_def = pbip_mod.check_report_json_text(
        '{"name": "v1"}',
        rel_path="R.Report/definition/pages/p1/visuals/v1/visual.json",
    )
    assert any("$schema" in item for item in missing_in_def)

    pbir_file = tmp_path / "R.Report" / "definition.pbir"
    pbir_file.parent.mkdir(parents=True)
    pbir_file.write_text(
        json.dumps(
            {
                "$schema": (
                    "https://developer.microsoft.com/json-schemas/fabric/item/report/"
                    "definitionProperties/2.0.0/schema.json"
                ),
                "version": "4.0",
            }
        ),
        encoding="utf-8",
    )
    assert pbip_mod.check_paths(tmp_path) == []


def test_pbip_dax_bpa_lint_on_tmdl() -> None:
    bad_tmdl = (
        "table Vendas\n"
        "\tmeasure Margem = SUM(Vendas[Lucro]) / SUM(Vendas[Receita])\n"
        "\tmeasure Seguro = IFERROR(1, 0)\n"
        "\tmeasure Complexa =\n"
        "\t\tCALCULATE(\n"
        "\t\t\tSUM(Vendas[Valor]),\n"
        "\t\t\tVendas[Ativo] = TRUE(),\n"
        '\t\t\tVendas[Canal] = "Online",\n'
        "\t\t\tREMOVEFILTERS(Vendas[Regiao]),\n"
        "\t\t\tKEEPFILTERS(Vendas[Ano] = 2025)\n"
        "\t\t)\n"
    )
    findings = pbip_mod.check_tmdl_text(bad_tmdl)
    reasons = [msg for _, msg in findings]
    assert any("DIVIDE(" in msg for msg in reasons)
    assert any("IFERROR()" in msg for msg in reasons)
    assert not any("VAR/RETURN" in msg for msg in reasons)

    analyzed = pbip_mod.analyze_tmdl_text(bad_tmdl)
    assert any(item.rule == "dax-var-return" and item.severity == "warning" for item in analyzed)

    strict_findings = pbip_mod.check_tmdl_text(bad_tmdl, strict_var_return=True)
    assert any("VAR/RETURN" in msg for _, msg in strict_findings)

    clean_tmdl = (
        "table Vendas\n"
        "\tmeasure Margem =\n"
        "\t\tVAR _Lucro = SUM(Vendas[Lucro])\n"
        "\t\tVAR _Receita = SUM(Vendas[Receita])\n"
        "\t\tVAR _Taxa = DIVIDE(_Lucro, _Receita, 0)\n"
        '\t\tVAR _Label = "a/b" // comentario com /\n'
        '\t\tVAR _Texto = "IFERROR(1, 0)"\n'
        "\t\tRETURN\n"
        "\t\t\t_Taxa\n"
        "\tmeasure Permitida = SUM(Vendas[A]) / SUM(Vendas[B]) // pbip-sanity: allow\n"
    )
    assert pbip_mod.check_tmdl_text(clean_tmdl) == []
    assert pbip_mod.analyze_tmdl_text(clean_tmdl) == []


@pytest.mark.parametrize(
    ("expr", "expect_divide"),
    [
        (
            "DIVIDE([Quant. propostas aprovadas s/ recon], "
            "[Quant. propostas analisadas s/ recon], 0)",
            False,
        ),
        ("[a]]/b]", False),
        ("[x] / [y]", True),
        ("SUM(Vendas[A]) / SUM(Vendas[B])", True),
    ],
)
def test_pbip_dax_bracket_identifiers_with_slash(expr: str, expect_divide: bool) -> None:
    tmdl = f"table Vendas\n\tmeasure Teste = {expr}\n"
    findings = pbip_mod.check_tmdl_text(tmdl)
    assert any("DIVIDE(" in msg for _, msg in findings) is expect_divide
    assert bool(findings) is expect_divide


@pytest.mark.parametrize(
    ("expr", "expect_divide"),
    [
        ("INT(_m / 100)", False),
        ('FORMAT([Meta] / 1000000, "0.0")', False),
        ("[v] / 100.5", False),
        ("[v] / (100)", False),
        ("[v] / ((1e6))", False),
        ("[v] / -100", False),
        ("[v] /\n\t\t1000", False),
        ("[v] / 0", True),
        ("[v] / 0.0", True),
        ("[v] / (0)", True),
        ("[v] / 0e0", True),
        ("[v] / -0", True),
        ("[v] / (100 + [y])", True),
        ("[v] / 2 ^ [n]", True),
        ("[a] / [b]", True),
        ("[a] / 100 / [b]", True),
        ("[Atual] / [Anterior] -1", True),
        ("[a] / [b] +100", True),
        ("[a] / 'T'[b] +2", True),
        ('[a] / "x" -3', True),
        ("[a] / [b]\n\t\t-1", True),
        ("[a] / /* c */ [b] -1", True),
        ("[a] / 100", False),
        ("[a] / 1e6", False),
    ],
)
def test_pbip_dax_constant_vs_dynamic_division(expr: str, expect_divide: bool) -> None:
    tmdl = f"table Vendas\n\tmeasure Teste = {expr}\n"
    findings = pbip_mod.check_tmdl_text(tmdl)
    assert any("DIVIDE(" in msg for _, msg in findings) is expect_divide
    assert bool(findings) is expect_divide


def test_pbip_dax_var_return_warns_by_default_and_strict_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tmdl = tmp_path / "Modelo.SemanticModel" / "definition" / "tables" / "Medidas.tmdl"
    tmdl.parent.mkdir(parents=True)
    tmdl.write_text(
        "table Vendas\n"
        "\tmeasure Complexa =\n"
        "\t\tCALCULATE(\n"
        "\t\t\tSUM(Vendas[Valor]),\n"
        "\t\t\tVendas[Ativo] = TRUE(),\n"
        '\t\t\tVendas[Canal] = "Online",\n'
        "\t\t\tREMOVEFILTERS(Vendas[Regiao]),\n"
        "\t\t\tKEEPFILTERS(Vendas[Ano] = 2025)\n"
        "\t\t)\n",
        encoding="utf-8",
    )

    code_default = pbip_mod.main(["--root", str(tmp_path)])
    captured_default = capsys.readouterr()
    assert code_default == 0
    assert "[pbip-sanity][warning]" in captured_default.err
    assert "VAR/RETURN" in captured_default.err
    assert "PBIP SANITY CHECK PASSED" in captured_default.out

    code_strict = pbip_mod.main(["--root", str(tmp_path), "--strict-var-return"])
    captured_strict = capsys.readouterr()
    assert code_strict == 1
    assert "[pbip-sanity]" in captured_strict.err
    assert "VAR/RETURN" in captured_strict.err


def test_pbip_baseline_write_filter_line_shift_stale_and_security(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tables_dir = tmp_path / "Modelo.SemanticModel" / "definition" / "tables"
    tables_dir.mkdir(parents=True)
    (tmp_path / ".git").mkdir()
    tmdl = tables_dir / "Medidas.tmdl"
    base_measures = (
        "\tmeasure Simples = [A] / [B]\n"
        "\tmeasure 'Ticket Médio' = [A] / [B]\n"
        "\tmeasure 'Taxa ''A = B''' = [A] / [B]\n"
    )
    tmdl.write_text("table Medidas\n" + base_measures, encoding="utf-8")

    assert pbip_mod.main(["--root", str(tmp_path), "--write-baseline"]) == 0
    capsys.readouterr()

    baseline_path = tmp_path / "harness" / "pbip-sanity-baseline.json"
    assert baseline_path.is_file()
    payload = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    entries = payload["entries"]
    assert len(entries) == 3
    assert all(set(item.keys()) == {"path", "measure", "rule"} for item in entries)
    assert entries == sorted(
        entries, key=lambda item: (item["path"], item["measure"], item["rule"])
    )
    assert [item["measure"] for item in entries] == [
        "Simples",
        "Taxa 'A = B'",
        "Ticket Médio",
    ]
    assert all(item["rule"] == "dax-divide" for item in entries)

    assert pbip_mod.main(["--root", str(tmp_path)]) == 0
    capsys.readouterr()

    # Deslocamento de linhas acima das medidas continua aprovado.
    tmdl.write_text(
        "table Medidas\n" + ("// comentario\n" * 5) + base_measures,
        encoding="utf-8",
    )
    assert pbip_mod.main(["--root", str(tmp_path)]) == 0
    capsys.readouterr()

    # Nova medida fora da baseline falha.
    tmdl.write_text(
        "table Medidas\n" + base_measures + "\tmeasure Nova = [X] / [Y]\n",
        encoding="utf-8",
    )
    code_new = pbip_mod.main(["--root", str(tmp_path)])
    captured_new = capsys.readouterr()
    assert code_new == 1
    assert "DIVIDE(" in captured_new.err

    # Medida corrigida gera aviso de obsoleta apenas em varredura completa.
    tmdl.write_text(
        "table Medidas\n"
        "\tmeasure Simples = DIVIDE([A], [B], 0)\n"
        "\tmeasure 'Ticket Médio' = [A] / [B]\n"
        "\tmeasure 'Taxa ''A = B''' = [A] / [B]\n",
        encoding="utf-8",
    )
    outro_tmdl = tables_dir / "Outro.tmdl"
    outro_tmdl.write_text("table Outro\n\tmeasure Ok = 1\n", encoding="utf-8")

    code_stale = pbip_mod.main(["--root", str(tmp_path)])
    captured_stale = capsys.readouterr()
    assert code_stale == 0
    assert "obsoleta" in captured_stale.err
    assert "Simples" in captured_stale.err

    code_partial = pbip_mod.main(["--root", str(tmp_path), str(outro_tmdl)])
    captured_partial = capsys.readouterr()
    assert code_partial == 0
    assert "obsoleta" not in captured_partial.err

    # Schemas invalidos de baseline falham fechado.
    bad_baselines = [
        "{invalid json",
        json.dumps({"version": 2, "entries": []}),
        json.dumps(
            {
                "version": 1,
                "entries": [
                    {
                        "path": "Modelo.SemanticModel/definition/tables/Medidas.tmdl",
                        "measure": "Simples",
                        "rule": "dax-divide",
                        "line": 2,
                    }
                ],
            }
        ),
        json.dumps(
            {
                "version": 1,
                "entries": [
                    {
                        "path": "Modelo.SemanticModel/definition/tables/Medidas.tmdl",
                        "measure": "Simples",
                        "rule": "tmdl-indent",
                    }
                ],
            }
        ),
        json.dumps(
            {
                "version": 1,
                "entries": [
                    {
                        "path": "R.Report/definition/pages/p1/visuals/v1/visual.json",
                        "measure": "x",
                        "rule": "pii",
                    }
                ],
            }
        ),
    ]
    for idx, raw_payload in enumerate(bad_baselines):
        bad_path = tmp_path / f"bad_baseline_{idx}.json"
        bad_path.write_text(raw_payload, encoding="utf-8")
        assert pbip_mod.main(["--root", str(tmp_path), "--baseline", str(bad_path)]) == 1
        capsys.readouterr()

    # PII, $schema invalido e indentacao TMDL com espaco continuam bloqueantes mesmo com baseline.
    visual_dir = tmp_path / "R.Report" / "definition" / "pages" / "p1" / "visuals" / "v1"
    visual_dir.mkdir(parents=True)
    pii_visual = visual_dir / "visual.json"
    pii_visual.write_text(
        json.dumps(
            {
                "$schema": (
                    "https://developer.microsoft.com/json-schemas/fabric/item/report/"
                    "definition/visualContainer/1.0.0/schema.json"
                ),
                "filterConfig": {
                    "filters": [_literal_filter_item("'" + SYNTHETIC_CPF_DIGITS + "'")]
                },
            }
        ),
        encoding="utf-8",
    )
    assert pbip_mod.main(["--root", str(tmp_path), str(pii_visual)]) == 1
    capsys.readouterr()

    bad_schema_visual = visual_dir.parent.parent / "v2" / "visual.json"
    bad_schema_visual.parent.mkdir(parents=True)
    bad_schema_visual.write_text(
        '{"$schema": "http://insecure.example/visualContainer.json"}',
        encoding="utf-8",
    )
    assert pbip_mod.main(["--root", str(tmp_path), str(bad_schema_visual)]) == 1
    capsys.readouterr()

    indent_tmdl = tables_dir / "Indent.tmdl"
    indent_tmdl.write_text("table Indent\n    measure M = 1\n", encoding="utf-8")
    assert pbip_mod.main(["--root", str(tmp_path), str(indent_tmdl)]) == 1
    capsys.readouterr()

    # Path traversal em --write-baseline falha sem escrever fora do root.
    proj_root = tmp_path / "proj"
    proj_root.mkdir()
    (proj_root / ".git").mkdir()
    outside_target = tmp_path / "fora.json"
    assert (
        pbip_mod.main(["--root", str(proj_root), "--baseline", "../fora.json", "--write-baseline"])
        == 1
    )
    assert not outside_target.exists()
    capsys.readouterr()

    # --baseline inexistente sem --write-baseline falha fechado.
    assert pbip_mod.main(["--root", str(proj_root), "--baseline", "nao_existe.json"]) == 1
    captured_missing = capsys.readouterr()
    assert "nao encontrado" in captured_missing.err

    # --write-baseline sem --baseline rejeita symlink apontando para fora de root.
    symlink_root = tmp_path / "sym_proj"
    (symlink_root / "harness").mkdir(parents=True)
    (symlink_root / ".git").mkdir()
    symlink_outside = tmp_path / "symlink_outside.json"
    symlink_baseline = symlink_root / "harness" / "pbip-sanity-baseline.json"
    try:
        symlink_baseline.symlink_to(symlink_outside)
    except (OSError, NotImplementedError):
        pass
    else:
        assert pbip_mod.main(["--root", str(symlink_root), "--write-baseline"]) == 1
        assert not symlink_outside.exists()
        capsys.readouterr()

    # --strict-var-return suprimido via --baseline e via comentario pbip-sanity: allow.
    strict_root = tmp_path / "strict_proj"
    strict_tables = strict_root / "M.SemanticModel" / "definition" / "tables"
    strict_tables.mkdir(parents=True)
    (strict_root / ".git").mkdir()
    strict_tmdl = strict_tables / "Medidas.tmdl"
    complex_body = (
        "\t\tCALCULATE(\n"
        "\t\t\tSUM(Vendas[Valor]),\n"
        "\t\t\tVendas[Ativo] = TRUE(),\n"
        '\t\t\tVendas[Canal] = "Online",\n'
        "\t\t\tREMOVEFILTERS(Vendas[Regiao]),\n"
        "\t\t\tKEEPFILTERS(Vendas[Ano] = 2025)\n"
        "\t\t)\n"
    )
    strict_tmdl.write_text(
        "table Medidas\n"
        "\tmeasure SemVar =\n"
        + complex_body
        + "\tmeasure Permitida = // pbip-sanity: allow\n"
        + complex_body,
        encoding="utf-8",
    )
    assert pbip_mod.main(["--root", str(strict_root), "--strict-var-return"]) == 1
    capsys.readouterr()
    strict_baseline = strict_root / "custom-baseline.json"
    assert (
        pbip_mod.main(
            [
                "--root",
                str(strict_root),
                "--strict-var-return",
                "--baseline",
                str(strict_baseline),
                "--write-baseline",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert (
        pbip_mod.main(
            [
                "--root",
                str(strict_root),
                "--strict-var-return",
                "--baseline",
                str(strict_baseline),
            ]
        )
        == 0
    )
    capsys.readouterr()


def _snapshot_tree(base: Path) -> dict[str, bytes]:
    return {
        path.relative_to(base).as_posix(): path.read_bytes()
        for path in sorted(base.rglob("*"))
        if path.is_file()
    }


def test_pbip_write_baseline_refuses_sensitive_or_invalid_targets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proj = tmp_path / "proj"
    tables_dir = proj / "Modelo.SemanticModel" / "definition" / "tables"
    tables_dir.mkdir(parents=True)
    (proj / ".git").mkdir()
    (tables_dir / "Medidas.tmdl").write_text(
        "table Medidas\n\tmeasure Simples = [A] / [B]\n", encoding="utf-8"
    )
    (proj / "harness").mkdir()
    (proj / "harness" / "core.toml").write_text("# core\n", encoding="utf-8")
    (proj / "harness" / "baseline.json").write_text('{"controls": []}\n', encoding="utf-8")
    (proj / "scripts" / "harness").mkdir(parents=True)
    (proj / "scripts" / "harness" / "x.json").write_text("{}\n", encoding="utf-8")
    (proj / ".agents").mkdir()
    (proj / ".agents" / "hooks.json").write_text('{"hooks": []}\n', encoding="utf-8")
    (proj / "foreign.json").write_text('{"a": 1}\n', encoding="utf-8")
    (proj / "mcp_config.json").write_text('{"version": 1, "entries": []}\n', encoding="utf-8")

    root = str(proj)
    refused: list[list[str]] = [
        ["--root", root, "--baseline", "harness/core.toml", "--write-baseline"],
        ["--root", root, "--baseline", "notes.txt", "--write-baseline"],
        ["--root", root, "--baseline", "harness/baseline.json", "--write-baseline"],
        ["--root", root, "--baseline", ".agents/hooks.json", "--write-baseline"],
        ["--root", root, "--baseline", ".claude/settings.json", "--write-baseline"],
        ["--root", root, "--baseline", "sub/.hidden/x.json", "--write-baseline"],
        ["--root", root, "--baseline", "scripts/harness/x.json", "--write-baseline"],
        ["--root", root, "--baseline", ".git/b.json", "--write-baseline"],
        ["--root", root, "--baseline", "mcp_config.json", "--write-baseline"],
        ["--root", root, "--baseline", "foreign.json", "--write-baseline"],
        ["--root", root, "--baseline", "harness/x.json:evil.json", "--write-baseline"],
        ["--root", root, "--baseline", "harness/baseline.json:x.json", "--write-baseline"],
        [
            "--root",
            root,
            "--write-baseline",
            str(proj / "Modelo.SemanticModel"),
        ],
    ]
    for argv in refused:
        before = _snapshot_tree(tmp_path)
        assert pbip_mod.main(argv) == 1, argv
        assert _snapshot_tree(tmp_path) == before, argv
        assert "[pbip-sanity]" in capsys.readouterr().err, argv

    # Raiz sem .git recusa (inclusive --root dentro de diretorio de configuracao) e uma home
    # simulada com .gemini/config tambem; nenhuma delas tem .git como ancestral.
    nogit = tmp_path / "nogit"
    nogit_tables = nogit / "Modelo.SemanticModel" / "definition" / "tables"
    nogit_tables.mkdir(parents=True)
    (nogit_tables / "M.tmdl").write_text("table M\n\tmeasure S = [A] / [B]\n", encoding="utf-8")
    (nogit / ".agents").mkdir()
    (nogit / ".agents" / "hooks.json").write_text('{"hooks": []}\n', encoding="utf-8")
    home = tmp_path / "home"
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".gemini" / "config" / "mcp_config.json").write_text("{}\n", encoding="utf-8")
    no_git_argvs = [
        ["--root", str(nogit), "--write-baseline"],
        ["--root", str(nogit / ".agents"), "--baseline", "hooks.json", "--write-baseline"],
        ["--root", str(home), "--write-baseline"],
    ]
    for argv in no_git_argvs:
        before = _snapshot_tree(tmp_path)
        assert pbip_mod.main(argv) == 1, argv
        assert _snapshot_tree(tmp_path) == before, argv
        assert "[pbip-sanity]" in capsys.readouterr().err, argv

    # Gravacao padrao e regravacao de baseline valida continuam funcionando.
    assert pbip_mod.main(["--root", root, "--write-baseline"]) == 0
    assert pbip_mod.main(["--root", root, "--write-baseline"]) == 0
    assert pbip_mod.main(["--root", root, "--baseline", "custom.json", "--write-baseline"]) == 0
    capsys.readouterr()
    assert (proj / "harness" / "pbip-sanity-baseline.json").is_file()
    assert (proj / "custom.json").is_file()

    # Worktree vinculada (.git e ARQUIVO) sob componente oculto acima da raiz e permitida.
    repo = tmp_path / "repo"
    wt_root = repo / ".claude" / "worktrees" / "wt1"
    wt_tables = wt_root / "Modelo.SemanticModel" / "definition" / "tables"
    wt_tables.mkdir(parents=True)
    (wt_root / ".git").write_text("gitdir: /sintetico/repo/.git/worktrees/wt1\n", encoding="utf-8")
    (wt_tables / "Medidas.tmdl").write_text(
        "table Medidas\n\tmeasure Simples = [A] / [B]\n", encoding="utf-8"
    )
    assert pbip_mod.main(["--root", str(wt_root), "--write-baseline"]) == 0
    capsys.readouterr()
    assert (wt_root / "harness" / "pbip-sanity-baseline.json").is_file()


def test_pbip_utf8_output_with_accented_path_under_cp1252(tmp_path: Path) -> None:
    tmdl = tmp_path / "Métricas B2C.tmdl"
    tmdl.write_text("table Metricas\n\tmeasure Taxa = [a] / [b]\n", encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "harness/packs/bi-pbip/scripts/check_pbip_sanity.py"),
            "--root",
            str(tmp_path),
        ],
        env={**os.environ, "PYTHONIOENCODING": "cp1252"},
        capture_output=True,
        check=False,
        timeout=60,
    )
    stdout_text = proc.stdout.decode("utf-8", errors="strict")
    stderr_text = proc.stderr.decode("utf-8", errors="strict")
    assert proc.returncode == 1
    assert "Métricas B2C.tmdl" in stderr_text
    assert "\ufffd" not in stdout_text + stderr_text


def test_contract_hashes_lf_normalization_write_and_security(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    contracts = repo / "contracts"
    contracts.mkdir(parents=True)
    (repo / ".git").mkdir()

    schema = contracts / "item.v1.schema.json"
    schema.write_bytes(b'{\r\n  "type": "object"\r\n}\r\n')

    # --write gera sidecar LF-normalizado e validacao subsequente aprova mesmo com CRLF.
    assert contract_hashes_mod.main(["--root", str(repo), "--write"]) == 0
    assert "CONTRACT HASHES WRITTEN (1 sidecar(s))" in capsys.readouterr().out

    sidecar = contracts / "item.v1.schema.sha256"
    assert sidecar.is_file()
    assert contract_hashes_mod.main(["--root", str(repo)]) == 0
    assert "CONTRACT HASHES CHECK PASSED" in capsys.readouterr().out

    # Alterar o schema sem atualizar o sidecar falha fechado.
    schema.write_bytes(b'{"type": "array"}\n')
    assert contract_hashes_mod.main(["--root", str(repo)]) == 1
    assert "SHA-256 mismatch" in capsys.readouterr().err

    # Travessia (..) no sidecar e rejeitada.
    sidecar.write_text("a" * 64 + "  contracts/../outside.json\n", encoding="utf-8")
    assert contract_hashes_mod.main(["--root", str(repo)]) == 1
    assert "contracts/" in capsys.readouterr().err

    # [ecosystem].contracts em harness.toml falha se contrato declarado estiver ausente.
    schema.write_bytes(b'{\n  "type": "object"\n}\n')
    assert contract_hashes_mod.main(["--root", str(repo), "--write"]) == 0
    capsys.readouterr()
    (repo / "harness.toml").write_text(
        '[project]\nname = "catalog"\n\n[ecosystem]\nrole = "producer"\n'
        'contracts = ["contracts/item.v1.schema.json", "contracts/missing.v1.schema.json"]\n',
        encoding="utf-8",
    )
    assert contract_hashes_mod.main(["--root", str(repo)]) == 1
    assert "missing contract" in capsys.readouterr().err

    # --write fora de repositorio Git e recusado.
    no_git = tmp_path / "no-git"
    (no_git / "contracts").mkdir(parents=True)
    (no_git / "contracts" / "a.schema.json").write_text("{}\n", encoding="utf-8")
    assert contract_hashes_mod.main(["--root", str(no_git), "--write"]) == 1
    assert ".git" in capsys.readouterr().err
    assert not (no_git / "contracts" / "a.schema.sha256").exists()

    # --write recusa arquivo fora de contracts/ e arquivos que nao sejam *.schema.json.
    assert contract_hashes_mod.main(["--root", str(repo), "--write", "harness.toml"]) == 1
    assert "contracts/" in capsys.readouterr().err
    assert (
        contract_hashes_mod.main(
            ["--root", str(repo), "--write", "contracts/item.v1.schema.sha256"]
        )
        == 1
    )
    assert "non-schema" in capsys.readouterr().err

    # --write recusa symlink apontando para fora de contracts/.
    outside_schema = tmp_path / "outside.schema.json"
    outside_schema.write_text('{"type": "object"}\n', encoding="utf-8")
    symlink_schema = contracts / "linked.schema.json"
    try:
        symlink_schema.symlink_to(outside_schema)
    except (OSError, NotImplementedError):
        pass
    else:
        assert (
            contract_hashes_mod.main(
                ["--root", str(repo), "--write", "contracts/linked.schema.json"]
            )
            == 1
        )
        assert "symlink" in capsys.readouterr().err
        assert not (contracts / "linked.schema.sha256").exists()


@pytest.mark.parametrize(("pack", "script", "rel", "content"), PROJECTED_FINDINGS)
def test_pack_scanner_runs_with_dotdir_harness_runtime(
    tmp_path: Path, pack: str, script: str, rel: str, content: str
) -> None:
    target = tmp_path / ".harness" / "packs" / pack / "scripts" / script
    target.parent.mkdir(parents=True)
    shutil.copyfile(REPO_ROOT / "harness" / "packs" / pack / "scripts" / script, target)
    runtime = tmp_path / ".harness" / "runtime"
    runtime.mkdir(parents=True)
    shutil.copyfile(
        REPO_ROOT / "scripts" / "harness" / "check_secrets.py", runtime / "check_secrets.py"
    )
    (tmp_path / ".harness" / "config.toml").write_text(
        '[project]\nname = "demo"\n', encoding="utf-8"
    )
    (tmp_path / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    for folder in ("", "ignored/"):
        finding = tmp_path / (folder + rel)
        finding.parent.mkdir(parents=True, exist_ok=True)
        finding.write_text(content, encoding="utf-8")
    git_argv = ["git", "-c", "core.fsmonitor=false", "-C", str(tmp_path)]
    subprocess.run([*git_argv, "init", "-q"], timeout=60, capture_output=True, check=True)
    subprocess.run([*git_argv, "add", "-A"], timeout=60, capture_output=True, check=True)

    result = subprocess.run(
        [sys.executable, "-B", str(target), "--root", str(tmp_path)],
        cwd=tmp_path,
        timeout=60,
        capture_output=True,
        text=True,
        check=False,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert rel in output
    assert "ignored/" not in output


def test_spark_and_pbip_find_root_accepts_dotdir_config(tmp_path: Path) -> None:
    dotdir_repo = tmp_path / "dotdir_repo"
    (dotdir_repo / ".harness").mkdir(parents=True)
    (dotdir_repo / ".harness" / "config.toml").write_text(
        '[project]\nname = "demo"\n', encoding="utf-8"
    )
    sub = dotdir_repo / "src" / "pkg"
    sub.mkdir(parents=True)

    assert spark_mod.find_root(sub) == dotdir_repo.resolve()
    assert pbip_mod.find_root(sub) == dotdir_repo.resolve()


def test_contract_hashes_reads_ecosystem_contracts_from_dotdir_with_legacy_fallback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dotdir_repo = tmp_path / "dotdir_contracts"
    (dotdir_repo / "contracts").mkdir(parents=True)
    (dotdir_repo / ".git").mkdir()
    (dotdir_repo / ".harness").mkdir()
    schema = dotdir_repo / "contracts" / "item.v1.schema.json"
    schema.write_bytes(b'{\n  "type": "object"\n}\n')
    assert contract_hashes_mod.main(["--root", str(dotdir_repo), "--write"]) == 0
    capsys.readouterr()

    (dotdir_repo / ".harness" / "config.toml").write_text(
        '[project]\nname = "catalog"\n\n[ecosystem]\nrole = "producer"\n'
        'contracts = ["contracts/item.v1.schema.json", "contracts/missing.v1.schema.json"]\n',
        encoding="utf-8",
    )
    assert contract_hashes_mod.main(["--root", str(dotdir_repo)]) == 1
    assert "missing contract `contracts/missing.v1.schema.json`" in capsys.readouterr().err

    # Fallback to legacy harness.toml when .harness/config.toml does not exist.
    legacy_repo = tmp_path / "legacy_contracts"
    (legacy_repo / "contracts").mkdir(parents=True)
    (legacy_repo / ".git").mkdir()
    (legacy_repo / "harness.toml").write_text(
        '[project]\nname = "legacy"\n\n[ecosystem]\nrole = "producer"\n'
        'contracts = ["contracts/missing.v1.schema.json"]\n',
        encoding="utf-8",
    )
    assert contract_hashes_mod.main(["--root", str(legacy_repo)]) == 1
    assert "missing contract `contracts/missing.v1.schema.json`" in capsys.readouterr().err


def test_pbip_sanity_resolves_dotdir_baseline_past_dot_filter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proj = tmp_path / "dotdir_bi"
    tables_dir = proj / "Modelo.SemanticModel" / "definition" / "tables"
    tables_dir.mkdir(parents=True)
    (proj / ".git").mkdir()
    (proj / ".harness" / "runtime").mkdir(parents=True)
    (proj / ".harness" / "packs" / "bi-pbip").mkdir(parents=True)
    (proj / ".harness" / "config.toml").write_text('[project]\nname = "bi"\n', encoding="utf-8")
    (proj / ".harness" / "baseline.json").write_text('{"controls": []}\n', encoding="utf-8")
    (proj / ".harness" / "runtime" / "x.json").write_text("{}\n", encoding="utf-8")
    (proj / ".harness" / "packs" / "bi-pbip" / "x.json").write_text("{}\n", encoding="utf-8")
    (proj / "harness").mkdir()
    (proj / "harness" / "baseline.json").write_text('{"controls": []}\n', encoding="utf-8")
    tmdl = tables_dir / "Medidas.tmdl"
    tmdl.write_text("table Medidas\n\tmeasure Simples = [A] / [B]\n", encoding="utf-8")

    root = str(proj)
    assert pbip_mod.main(["--root", root, "--write-baseline"]) == 0
    capsys.readouterr()

    dotdir_baseline = proj / ".harness" / "pbip-sanity-baseline.json"
    assert dotdir_baseline.is_file()
    assert not (proj / "harness" / "pbip-sanity-baseline.json").exists()

    # Subsequent scan reads .harness/pbip-sanity-baseline.json automatically.
    assert pbip_mod.main(["--root", root]) == 0
    capsys.readouterr()

    # Sensitive/hidden targets remain blocked.
    refused = [
        ["--root", root, "--baseline", ".harness/baseline.json", "--write-baseline"],
        ["--root", root, "--baseline", ".harness/runtime/x.json", "--write-baseline"],
        ["--root", root, "--baseline", ".harness/packs/bi-pbip/x.json", "--write-baseline"],
        ["--root", root, "--baseline", "harness/baseline.json", "--write-baseline"],
        ["--root", root, "--baseline", ".secret/x.json", "--write-baseline"],
    ]
    for argv in refused:
        before = _snapshot_tree(tmp_path)
        assert pbip_mod.main(argv) == 1, argv
        assert _snapshot_tree(tmp_path) == before, argv
        assert "[pbip-sanity]" in capsys.readouterr().err, argv

    # Legacy fallback without .harness/ uses harness/pbip-sanity-baseline.json.
    legacy = tmp_path / "legacy_bi"
    legacy_tables = legacy / "Modelo.SemanticModel" / "definition" / "tables"
    legacy_tables.mkdir(parents=True)
    (legacy / ".git").mkdir()
    (legacy_tables / "Medidas.tmdl").write_text(
        "table Medidas\n\tmeasure Simples = [A] / [B]\n", encoding="utf-8"
    )
    assert pbip_mod.main(["--root", str(legacy), "--write-baseline"]) == 0
    capsys.readouterr()
    assert (legacy / "harness" / "pbip-sanity-baseline.json").is_file()
    assert pbip_mod.main(["--root", str(legacy)]) == 0
    capsys.readouterr()


def test_pbip_sanity_reads_legacy_baseline_fallback_with_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "dotdir_fallback"
    tables_dir = proj / "Modelo.SemanticModel" / "definition" / "tables"
    tables_dir.mkdir(parents=True)
    (proj / ".git").mkdir()
    (proj / ".harness").mkdir()
    (proj / ".harness" / "config.toml").write_text('[project]\nname = "bi"\n', encoding="utf-8")
    (tables_dir / "Medidas.tmdl").write_text(
        "table Medidas\n\tmeasure Simples = [A] / [B]\n", encoding="utf-8"
    )
    (proj / "harness").mkdir()
    valid_baseline = json.dumps(
        {
            "version": 1,
            "entries": [
                {
                    "path": "Modelo.SemanticModel/definition/tables/Medidas.tmdl",
                    "measure": "Simples",
                    "rule": "dax-divide",
                }
            ],
        }
    )
    (proj / "harness" / "pbip-sanity-baseline.json").write_text(
        valid_baseline + "\n", encoding="utf-8"
    )
    capsys.readouterr()

    # 1) Legacy fallback in .harness/ layout succeeds (0) with read-only migration warning.
    assert pbip_mod.main(["--root", str(proj)]) == 0
    err = capsys.readouterr().err
    assert "[pbip-sanity][warning]" in err
    assert "harness/pbip-sanity-baseline.json" in err

    # 2) Invalid JSON in legacy fallback fails closed (exit 1).
    (proj / "harness" / "pbip-sanity-baseline.json").write_text("{invalid", encoding="utf-8")
    assert pbip_mod.main(["--root", str(proj)]) == 1
    assert "[pbip-sanity] Baseline invalida:" in capsys.readouterr().err

    # 3) When both exist, .harness/ takes precedence and warns about remaining legacy file.
    (proj / ".harness" / "pbip-sanity-baseline.json").write_text(
        valid_baseline + "\n", encoding="utf-8"
    )
    other_baseline = json.dumps(
        {
            "version": 1,
            "entries": [
                {
                    "path": "Modelo.SemanticModel/definition/tables/Medidas.tmdl",
                    "measure": "Outra",
                    "rule": "dax-divide",
                }
            ],
        }
    )
    (proj / "harness" / "pbip-sanity-baseline.json").write_text(
        other_baseline + "\n", encoding="utf-8"
    )
    assert pbip_mod.main(["--root", str(proj)]) == 0
    both_err = capsys.readouterr().err
    assert "[pbip-sanity][warning]" in both_err
    assert "harness/pbip-sanity-baseline.json" in both_err

    # 4) --write-baseline without --baseline in .harness/ writes only .harness/, keeping legacy.
    proj_write = tmp_path / "dotdir_write"
    write_tables = proj_write / "Modelo.SemanticModel" / "definition" / "tables"
    write_tables.mkdir(parents=True)
    (proj_write / ".git").mkdir()
    (proj_write / ".harness").mkdir()
    (proj_write / ".harness" / "config.toml").write_text(
        '[project]\nname = "bi"\n', encoding="utf-8"
    )
    (write_tables / "Medidas.tmdl").write_text(
        "table Medidas\n\tmeasure Simples = [A] / [B]\n", encoding="utf-8"
    )
    (proj_write / "harness").mkdir()
    legacy_untouched = b'{"version": 1, "entries": []}\n'
    (proj_write / "harness" / "pbip-sanity-baseline.json").write_bytes(legacy_untouched)

    assert pbip_mod.main(["--root", str(proj_write), "--write-baseline"]) == 0
    capsys.readouterr()
    assert (proj_write / ".harness" / "pbip-sanity-baseline.json").is_file()
    assert (proj_write / "harness" / "pbip-sanity-baseline.json").read_bytes() == legacy_untouched

    # 5) Legacy symlink resolving outside repo root is NOT read as fallback.
    proj_escape = tmp_path / "dotdir_escape"
    esc_tables = proj_escape / "Modelo.SemanticModel" / "definition" / "tables"
    esc_tables.mkdir(parents=True)
    (proj_escape / ".git").mkdir()
    (proj_escape / ".harness").mkdir()
    (proj_escape / ".harness" / "config.toml").write_text(
        '[project]\nname = "bi"\n', encoding="utf-8"
    )
    (esc_tables / "Medidas.tmdl").write_text(
        "table Medidas\n\tmeasure Simples = [A] / [B]\n", encoding="utf-8"
    )
    (proj_escape / "harness").mkdir()
    legacy_link_path = proj_escape / "harness" / "pbip-sanity-baseline.json"
    outside = tmp_path / "outside_baseline.json"
    outside.write_text(valid_baseline + "\n", encoding="utf-8")

    orig_resolve = Path.resolve

    def _fake_resolve(self: Path, strict: bool = False) -> Path:
        return outside if self == legacy_link_path else orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _fake_resolve)
    assert pbip_mod.main(["--root", str(proj_escape)]) == 1
    esc_err = capsys.readouterr().err
    assert "dax" in esc_err.lower() or "divide" in esc_err.lower()
