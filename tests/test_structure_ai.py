"""The report as text, for an AI agent (jsa/structure/ai.py)."""
from pathlib import Path

from jsa.structure import ai, report, report_html
from jsa.structure.coverage import NOT_INSTALLABLE, Result

FINDING = {"id": "f1", "rule": "sudo_rpc", "addon": "shop", "file": "models/order.py", "line": 7, "where": "Order.pay",
           "code": "self.sudo().write(\n    vals)", "why": "sudo() in pay, a public method"}
MUTANT = {"id": "m1", "file": "models/order.py", "line": 12, "function": "Order.total", "op": "remove a call",
          "original": "self._check()", "mutated": "", "status": "survived", "new": True}


def written(tmp_path: Path, results: dict, extra: dict, **kwargs) -> Path:
    report.write_reports({name: 10 for name in results}, {name: ["base"] for name in results}, results, tmp_path, extra,
                         {"profile": "19", "date": "2026-12-26"}, overview=False, **kwargs)
    return tmp_path / "ai"


def test_the_folder_for_an_ai_agent(tmp_path):
    shop = Result(60, tests=3, failed=["T.test_a", "T.test_old"], statements=10, covered=6, files={"models/order.py": "3-5"},
                  reasons={"T.test_a": "AssertionError: 2 != 3\n  shop/tests/test_a.py:9 in test_a: x"})
    broken = Result(NOT_INSTALLABLE, note="install failed", error="ParseError: data.xml:2")
    extra = {"shop": {"security": [FINDING, {**FINDING, "id": "f2"}], "whole": {
        "coverage": 70, "tests": 3, "failed": ["T.test_a", "T.test_b"], "reasons": {"T.test_b": "KeyError: 'x'"}}},
             "broken": {"security": []}}
    folder = written(tmp_path, {"shop": shop, "broken": broken, "late": None}, extra, reviewed={"f2": "fine"},
                     kept={"late": {"coverage": 50}}, roots=[Path("/work/custom")])
    assert sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.md")) == [
        "README.md", "addons/broken.md", "addons/late.md", "addons/shop.md", "summary.md"]
    guide = (folder / "README.md").read_text(encoding="utf-8")
    assert f"  - `{Path('/work/custom')}`" in guide and "reviewed.toml" in guide and "{" not in guide
    assert f"`{tmp_path}`: `coverage_addon_odoo.log`" in guide
    text = (folder / "addons" / "shop.md").read_text(encoding="utf-8")
    assert "- `T.test_a`\n  ```\n  AssertionError: 2 != 3\n    shop/tests/test_a.py:9 in test_a: x\n  ```\n" in text
    assert "- `T.test_old`\n  (why: run `jsa coverage shop`)" in text  # measured by jsa 0.56 or older
    assert "## Failing only with all the addons (whole)\n\n- `T.test_b`\n  ```\n  KeyError: 'x'\n" in text
    assert "- `models/order.py`: 3-5" in text
    assert "`models/order.py:7` " in text and "`self.sudo().write( vals)` (id f1)" in text and "f2" not in text  # reviewed
    assert "### sudo() in a method callable over RPC\n\nA public method of a model" in text  # what the rule looks for
    assert "### Web route" not in text  # no finding of the other rules
    assert "- Security review: 1 to review, 1 reviewed" in text
    assert "ParseError: data.xml:2" in (folder / "addons" / "broken.md").read_text(encoding="utf-8")
    assert "out of date, the code changed since" in (folder / "addons" / "late.md").read_text(encoding="utf-8")
    summary = (folder / "summary.md").read_text(encoding="utf-8")
    assert "| shop | 60% | 70% | 2 of 3 | – | – | 1 |" in summary
    assert "| broken | not installable | – | – | – | – | 0 |" in summary and "| late | out of date | – | – |" in summary
    assert "- Failing tests: shop: `T.test_a`, `T.test_old`; with all the addons (whole): `T.test_b`" in summary
    assert "<" not in summary.replace("<addon>", "") and "&" not in summary

    written(tmp_path, {"shop": shop}, extra)  # the other addons are gone
    assert [p.name for p in (folder / "addons").iterdir()] == ["shop.md"]


def test_the_changes_no_test_notices_as_text():
    meta = {"mutation": {"shop": {"mutants": [MUTANT, {**MUTANT, "id": "m2"}, {**MUTANT, "id": "m3", "status": "killed"}]}},
            "reviewed_changes": {"m2": "logs only"}}
    text = ai._addon("shop", {"shop": {"coverage": 100, "tests": 1, "failed": []}}, {}, meta, "now")
    assert "- Mutation testing: 1 changes noticed by the tests, 2 not noticed (1 reviewed), 0 in code no test runs" in text
    assert "`models/order.py:12` Order.total: " in text and "(id m1)" in text and "m2" not in text
    text = ai._addon("shop", {"shop": {}}, {}, {"mutation_outdated": {"shop": {}}}, "now")
    assert "Coverage and tests: never measured" in text and "Mutation testing: out of date" in text


def test_needs_attention_says_the_same_in_both():
    state = {"shop": {"coverage": 50, "tests": 2, "failed": ["T.a"]}}
    html = report_html.needs_attention(state, report.summarize(state), None, None, None, {})
    assert ai.as_text(html) == "1 still to fix\n\n- Failing tests: shop: `T.a`"


def test_an_addon_out_of_date_is_not_a_coverage_going_down():
    state = {"shop": {"coverage": 40, "statements": 10, "covered": 4}, "changed": {}}
    summary, before = report.summarize(state), {**report.summarize(state), "coverage": 70.0}
    assert "Coverage down" in report_html.needs_attention(state, summary, before, None, None, {})
    assert "Coverage down" not in report_html.needs_attention(state, summary, before, None, None, {"coverage_outdated": ["changed"]})
