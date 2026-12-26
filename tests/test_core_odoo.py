from jsa.core import odoo
from jsa.core.odoo import LogInfo
from jsa.structure import report_html
from jsa.structure.coverage import Result, describe

LOG = """\
1 INFO db odoo.addons.shop.tests.test_web: jsa: setUpClass TestWeb: test_tour test_page
1 INFO db odoo.addons.shop.tests.test_web: Starting TestWeb.test_page ...
1 INFO db odoo.addons.shop.tests.test_web: Starting TestWeb.test_tour ...
1 WARNING db odoo.addons.shop.tests.test_web.TestWeb.test_tour: websocket-client module is not installed
1 INFO db odoo.addons.shop.tests.test_web: skipped TestWeb.test_tour : websocket-client module is not installed
1 INFO db odoo.addons.shop.tests.test_web: skipped Subtest TestWeb.test_page (<subtest>) : one case only
1 INFO db odoo.addons.shop.tests.test_scale: jsa: setUpClass TestScale: test_weight test_price
1 INFO db odoo.tests.suite: skipped setUpClass (odoo.addons.shop.tests.test_scale.TestScale) : needs a scale
""".splitlines()


def test_a_skipped_test_is_not_counted_as_passed():
    info = LogInfo()
    for line in LOG:
        info.feed(line)
    assert info.tests["shop"] == 1 and not info.failed_tests  # test_page; until 0.54: 2 passed
    assert info.skipped_tests == {"shop": {"TestWeb.test_tour": "websocket-client module is not installed",
                                           "TestScale.test_weight": "needs a scale", "TestScale.test_price": "needs a scale"}}
    assert list(odoo.skipped_lines(info.skipped_tests["shop"])) == [
        "ℹ️ 2 tests skipped (needs a scale): TestScale.test_weight, TestScale.test_price",
        "⚠️ 1 test skipped (websocket-client module is not installed, see jsa doctor): TestWeb.test_tour"]


def test_the_report_shows_the_skipped_tests():
    result = Result(80, tests=1, skipped={"TestWeb.test_tour": "Chrome <not> found"})
    assert describe(result) == "80% coverage, 1 test(s), 1 skipped"
    entry = {"coverage": 80, "tests": 1, "failed": [], "skipped": result.skipped}
    assert "1 passed" in report_html._tests_html(entry) and "1 skipped</span>" in report_html._tests_html(entry)
    assert "no tests" in report_html._tests_html({**entry, "tests": 0})  # all of them skipped
    assert "skipped" not in report_html._tests_html({"coverage": 80, "tests": 1, "failed": []})  # measured before 0.55
    assert ("<h3>Skipped tests</h3><ul><li><code>TestWeb.test_tour</code>: Chrome &lt;not&gt; found</li></ul>"
            in report_html._detail("shop", entry, {}, [], {}))


def test_the_browser_is_found_like_odoo_does(tmp_path, monkeypatch):
    chosen = tmp_path / "chrome"
    chosen.write_text("")
    monkeypatch.setattr(odoo.shutil, "which", lambda name: "/usr/bin/chromium" if name == "chromium" else None)
    monkeypatch.setenv("ODOO_BROWSER_BIN", str(chosen))
    assert odoo.browser() == str(chosen)
    monkeypatch.setenv("ODOO_BROWSER_BIN", str(tmp_path / "gone"))  # Odoo looks for another one
    assert odoo.browser() == "/usr/bin/chromium"
    monkeypatch.setattr(odoo.shutil, "which", lambda name: None)
    assert odoo.browser() is None
