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


FAILURES = """\
2026-12-26 12:21:35,841 150146 INFO db odoo.addons.shop.tests.test_price: Starting TestPrice.test_total ...
2026-12-26 12:21:35,841 150146 ERROR db odoo.addons.shop.tests.test_price: FAIL: TestPrice.test_total
Traceback (most recent call last):
  File "/work/custom/shop/tests/test_price.py", line 9, in test_total
    self.assertEqual(self.order.total(), 3)
  File "/work/custom/shop/models/order.py", line 41, in total
    return self.env["shop.rate"].apply(2)
           ~~~~~~~~^^^^^^^^^^^^^
  File "/work/odoo/odoo/api.py", line 550, in __getitem__
    return self.registry[model_name](self, (), ())
           ~~~~~~~~~~~~~^^^^^^^^^^^^
AssertionError: 2 != 3
- 2
+ 3 : the total
 
2026-12-26 12:21:35,842 150146 ERROR db odoo.addons.shop.tests.test_price: FAIL: Subtest TestPrice.test_rates (rate=1)
Traceback (most recent call last):
  File "/work/custom/shop/tests/test_price.py", line 20, in test_rates
    self.assertTrue(rate)
AssertionError: 0 is not true
 
2026-12-26 12:21:35,843 150146 ERROR db odoo.addons.shop.tests.test_price: FAIL: Subtest TestPrice.test_rates (rate=2)
Traceback (most recent call last):
AssertionError: another one
 
2026-12-26 12:21:35,844 150146 INFO db odoo.modules.loading: Module shop loaded in 0.23s
"""

BROKEN = """\
2026-12-26 09:14:48,101 5911 INFO db odoo.modules.loading: Loading module shop (12/12)
2026-12-26 09:14:48,101 5911 ERROR db odoo.modules.registry: Failed to load registry
Traceback (most recent call last):
  File "/work/odoo/odoo/tools/convert.py", line 390, in id_get
    raise ValueError("External ID not found")
ValueError: External ID not found in the system: shop.nope

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "/work/odoo/odoo/tools/convert.py", line 626, in _tag_root
    raise ParseError(msg)
odoo.tools.convert.ParseError: while parsing /work/custom/shop/data/data.xml:2, somewhere inside
<record id="x" model="res.partner"/>
2026-12-26 09:14:48,104 5911 CRITICAL db odoo.service.server: Failed to initialize database `db`.
Traceback (most recent call last):
SystemExit: the same again
"""


def read(log: str) -> LogInfo:
    info = LogInfo()
    for line in log.splitlines(keepends=True):
        info.feed(line)
    return info


def test_why_a_test_failed():
    info = read(FAILURES)
    assert info.failed_tests == {"shop": ["TestPrice.test_total", "TestPrice.test_rates"]}  # subtests: one test
    assert info.reasons("shop", {"shop"}) == {
        "TestPrice.test_total": """\
AssertionError: 2 != 3
- 2
+ 3 : the total
  shop/tests/test_price.py:9 in test_total: self.assertEqual(self.order.total(), 3)
  shop/models/order.py:41 in total: return self.env["shop.rate"].apply(2)""",  # not the frames of Odoo
        "TestPrice.test_rates": """\
AssertionError: 0 is not true
  shop/tests/test_price.py:20 in test_rates: self.assertTrue(rate)"""}
    assert info.tests["shop"] == 1 and info.loaded == []


def test_why_an_addon_cannot_be_installed():
    info = read(BROKEN)
    assert info.culprit == "shop"
    assert odoo.reason(info.logged[()], {"shop"}) == """\
odoo.tools.convert.ParseError: while parsing /work/custom/shop/data/data.xml:2, somewhere inside
<record id="x" model="res.partner"/>
caused by: ValueError: External ID not found in the system: shop.nope
  /work/odoo/odoo/tools/convert.py:626 in _tag_root: raise ParseError(msg)"""  # no place in the addon: the last one


def test_a_long_reason_is_cut_and_a_missing_one_is_empty():
    long = odoo.reason(["AssertionError: " + "x" * 5000], ())
    assert len(long) < 1600 and long.endswith("… (the rest in the log)")
    assert odoo.reason([], ()) == ""
    info = LogInfo(failed_tests={"shop": ["T.a"]})
    assert info.reasons("shop", ()) == {}
