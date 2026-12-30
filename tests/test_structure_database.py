import json

import pytest
import typer

from jsa.core import config, odoo_db, pg
from jsa.core.ui import plural
from jsa.db import databases
from jsa.structure import codebase, database, report, report_html

# a small database: a group made by hand implies the settings administrator; the warehouse lead implies Inventory /
# User twice (directly and through ACME / Warehouse); a restricting rule of the key accounts never restricts (they
# also get All Documents, whose rule lets every record through); a group of nothing
GROUPS = {
    "base.group_user": ["Role / User", "std", []],
    "base.group_erp_manager": ["Administration / Access Rights", "std", ["base.group_user"]],
    "base.group_system": ["Administration / Settings", "std", ["base.group_erp_manager"]],
    "sales_team.group_sale_salesman": ["Sales / Own Documents", "std", ["base.group_user"]],
    "sales_team.group_sale_salesman_all_leads": ["Sales / All Documents", "std", ["sales_team.group_sale_salesman"]],
    "stock.group_stock_user": ["Inventory / User", "std", ["base.group_user"]],
    "acme_sale.group_key_account": ["ACME / Key Account", "code", ["sales_team.group_sale_salesman_all_leads"]],
    "acme_stock.group_warehouse": ["ACME / Warehouse", "code", ["stock.group_stock_user"]],
    "acme_stock.group_warehouse_lead": ["ACME / Warehouse Lead", "code", ["acme_stock.group_warehouse", "stock.group_stock_user"]],
    "db:17": ["ACME / Sales Manager (old)", "db", ["base.group_system"]],
    "db:23": ["ACME / Old team", "db", []],
}
DATA = {
    "groups": GROUPS,
    "users": {"2": ["Bob", ["acme_sale.group_key_account"]], "3": ["David", ["db:17"]], "4": ["Chloé", ["acme_stock.group_warehouse_lead"]]},
    "access": [["sale.order", "sales_team.group_sale_salesman", "rwc", "sale.access_sale_order", "std"],
               ["acme.zone", None, "r", "acme_stock.access_zone_all", "code"]],
    "rules": [["sale.order", ["sales_team.group_sale_salesman"], "[('user_id', '=', user.id)]", "personal", "std", "rwcd"],
              ["sale.order", ["sales_team.group_sale_salesman_all_leads"], "[(1, '=', 1)]", "see all", "std", "rwcd"],
              ["sale.order", ["acme_sale.group_key_account"], "[('partner_id.x_key', '=', user.id)]", "key accounts", "db", "rw"],
              ["sale.order", [], "[('company_id', 'in', company_ids)]", "companies", "std", "rwcd"]],
    "menus": {},
}


def test_where_a_record_comes_from():
    custom = {"acme_sale", "acme_stock"}
    assert database.origin(None, custom) == "db" and database.origin("__export__", custom) == "db"
    assert database.origin("studio_customization", custom) == "db" and database.origin("acme_sale", custom) == "code"
    assert database.origin("sale", custom) == "std"
    assert database.category("ir.ui.view", "studio_customization", None) == "studio"
    assert database.category("ir.actions.server", None, "records.write({})") == "code"
    assert database.category("ir.model.fields", None, None) == "fields"
    assert database.category("ir.rule", "__export__", None) == "security"
    assert database.category("ir.ui.menu", None, None) == "ui"


def test_the_groups_a_user_was_given():
    closure = database.closures({k: g[2] for k, g in GROUPS.items()})
    assert closure["acme_stock.group_warehouse_lead"] >= {"stock.group_stock_user", "base.group_user"}
    # Odoo 17 also stores the groups implied: only those no other of the user's groups implies were given
    stored = {"acme_stock.group_warehouse_lead", "acme_stock.group_warehouse", "stock.group_stock_user", "base.group_user"}
    assert database.given(stored, closure) == ["acme_stock.group_warehouse_lead"]
    assert database.given({"base.group_user", "stock.group_stock_user"}, closure) == ["stock.group_stock_user"]
    assert database.closures({"a": ["b"], "b": ["a"]}) == {"a": {"a", "b"}, "b": {"a", "b"}}  # a cycle stops
    assert database.perms({"perm_read": True, "perm_unlink": True}) == "rd"
    assert all(database.universal(d) for d in ("[(1, '=', 1)]", '[(1,"=",1)]', "[]", "", None))
    assert not database.universal("[('user_id', '=', user.id)]")


def test_what_looks_wrong_in_the_groups():
    found = database.findings(DATA)
    assert ["risk", "db:17", "base.group_system", 1] in found  # David can change every setting
    assert ["dup", "acme_stock.group_warehouse_lead", "stock.group_stock_user", "acme_stock.group_warehouse"] in found
    assert ["noeffect", "key accounts", "sale.order", "acme_sale.group_key_account",
            "sales_team.group_sale_salesman_all_leads"] in found
    assert ["unused", "db:23"] in found and ["db", ["db:17", "db:23"]] in found
    # the personal rule of Odoo restricts the users of Own Documents only: not reported; nor the global rule
    assert not any(f[0] == "noeffect" and f[1] in ("personal", "companies") for f in found)
    one_group = {**DATA, "rules": [["m", ["g"], "[('a', '=', 1)]", "narrow", "db", "r"], ["m", ["g"], "[]", "open", "db", "rw"]],
                 "groups": {"g": ["G", "db", []]}, "users": {}}
    assert ["noeffect", "narrow", "m", "g", "g"] in database.findings(one_group)  # the same group has both
    wider = {**one_group, "rules": [["m", ["g"], "[('a', '=', 1)]", "narrow", "db", "rw"], ["m", ["g"], "[]", "open", "db", "r"]]}
    assert not any(f[0] == "noeffect" for f in database.findings(wider))  # the open rule does not cover write


def test_the_graph_of_the_groups():
    data = {**DATA, "findings": database.findings(DATA)}
    dot = database.groups_dot(data)
    assert '"db:17" [label="ACME / Sales Manager (old)", class="db"];' in dot
    assert '"acme_stock.group_warehouse" [label="ACME / Warehouse", class="code"];' in dot
    assert '"stock.group_stock_user" [label="Inventory / User", class="std"];' in dot  # linked to a custom one
    assert '"base.group_erp_manager"' not in dot  # not linked to a custom one: left out
    assert '"db:17" -> "base.group_system" [class="risk"];' in dot
    assert '"acme_stock.group_warehouse_lead" -> "stock.group_stock_user" [class="dup"];' in dot
    assert database.groups_dot({"groups": {"base.group_user": ["User", "std", []]}, "findings": []}) is None
    assert database.dot_label('A "quoted" name') == 'A \\"quoted\\" name'


def test_what_is_made_in_the_database(monkeypatch):
    cols = {"ir_act_server": {"name": "jsonb", "usage": "character varying"}, "ir_cron": {}, "ir_ui_view": {"website_id": "integer"},
            "ir_model_fields": {}, "ir_model": {}, "res_groups": {"privilege_id": "integer", "name": "jsonb"},
            "ir_model_access": {}, "ir_rule": {}, "ir_act_window": {}, "ir_act_report_xml": {}, "ir_ui_menu": {}, "mail_template": {}}
    kinds = {k[0]: k for k in database.made_here(cols)}
    assert "base.automation" not in kinds and "mail.template" in kinds  # only the tables of the installed modules
    assert kinds["ir.ui.view"][5] == "t.website_id IS NULL"  # the website pages and their edits left out
    assert "res_groups_privilege" in kinds["res.groups"][3] and "(t.name->>'en_US')" in kinds["ir.actions.server"][3]
    assert "ir_module_category" in database.made_here({**cols, "res_groups": {"category_id": "integer"}})[5][3]  # Odoo 17
    answers = {
        "ir_act_server t": [{"id": 4, "name": "Recompute", "about": "sale.order", "day": "2026-01-02", "who": "Alice",
                             "module": None, "xml": None, "code": "records.write({})"}],
        "ir_ui_view t": [{"id": 9, "name": "Studio view", "about": "res.partner", "day": "2026-01-03", "who": None,
                          "module": "studio_customization", "xml": "v1", "code": None}],
        "ir_model_access t": [{"id": 7, "name": "zone read", "about": "acme.zone", "day": None, "who": None,
                               "module": "__export__", "xml": "access_7", "code": None}],
    }
    monkeypatch.setattr(odoo_db, "rows", lambda db, sql: next((v for k, v in answers.items() if f"FROM {k}" in sql), []))
    items = {i["id"]: i for i in database.made_in_database("db", cols)}
    assert items["ir_act_server:4"]["category"] == "code" and items["ir_act_server:4"]["when"] == "2026-01-02, Alice"
    assert items["ir_ui_view:9"]["category"] == "studio" and items["ir_ui_view:9"]["xml"] == "studio_customization.v1"
    assert items["ir_model_access:7"]["category"] == "security" and items["ir_model_access:7"]["when"] == ""
    monkeypatch.setattr(odoo_db, "rows", lambda db, sql: [
        {"id": 1, "name": "res.users.groups", "about": "res.users", "day": "2026-01-01", "who": None, "module": "base",
         "xml": "user_groups_view", "noupdate": False},
        {"id": 2, "name": "sale.order.form", "about": "sale.order", "day": "2026-01-04", "who": "Alice", "module": "sale",
         "xml": "view_order_form", "noupdate": False},
        {"id": 3, "name": "mail.template.form", "about": "mail.template", "day": "2026-01-05", "who": None,
         "module": "acme_sale", "xml": "template_form", "noupdate": True}])
    edited = database.edited_views("db", cols)
    assert [(i["xml"], i["update"]) for i in edited] == [("sale.view_order_form", "lost at the next update of sale"),
                                                         ("acme_sale.template_form", "kept (noupdate)")]  # Odoo's own view left out
    modules = database.module_items({"base", "sale", "acme_old", "acme_sale", "studio_customization"},
                                    {"acme_sale": {}, "acme_hr": {}, "acme_off": {"installable": False}}, {"base", "sale"})
    assert [(i["kind"], i["name"]) for i in modules] == [("Installed, in no addons path", "acme_old"),
                                                         ("In the code, not installed here", "acme_hr")]


def test_a_scan_is_saved_and_tags_what_is_new(tmp_path, monkeypatch, capsys):
    made = [{"id": "ir_rule:1", "category": "security", "kind": "Record rule", "name": "old", "about": "", "xml": None,
             "when": "", "code": None}]
    monkeypatch.setattr(odoo_db, "columns", lambda db: {})
    monkeypatch.setattr(odoo_db, "installed_modules", lambda db: {"base"})
    monkeypatch.setattr(odoo_db, "enterprise_modules", lambda db: [odoo_db.EnterpriseModule("web_studio", True, [])])
    monkeypatch.setattr(odoo_db, "rows", lambda db, sql: [{"latest_version": "19.0.1.3"}])
    monkeypatch.setattr(database, "made_in_database", lambda db, cols: [dict(i) for i in made])
    monkeypatch.setattr(database, "edited_views", lambda db, cols: [])
    monkeypatch.setattr(database, "groups_of", lambda db, cols, custom, roots: {**DATA, "findings": []})
    monkeypatch.setattr(database, "profile_addons", lambda profile: {"base": None})
    first = database.scan("prod", "19", {}, [tmp_path / "roots"], tmp_path)
    assert first["odoo"] == "19" and first["profile"] == "19" and not first["items"][0]["new"]  # a first scan: nothing new
    assert first["enterprise"] == {"needed": [], "apps": ["web_studio"], "others": []}
    made.append({**made[0], "id": "ir_rule:2", "name": "new one"})
    second = database.scan("prod", "19", {}, [tmp_path / "roots"], tmp_path)
    assert [i["new"] for i in second["items"]] == [False, True] and second["previous"] == first["date"]
    assert "🗄️ Database prod: 2 thing(s) not in the code (+1 new)" in capsys.readouterr().out
    assert database.last_scan(tmp_path)["date"] == second["date"]
    (tmp_path / "database" / "broken.json").write_text("{")
    assert database.last_scan(tmp_path)["db"] == "prod" and database.last_scan(tmp_path / "none") is None


SCAN = {"db": "acme_prod", "date": "2026-12-08T10:00:00", "odoo": "19", "profile": "19", "previous": "2026-12-01T10:00:00",
        "items": [{"id": "ir_act_server:4", "category": "code", "kind": "Server action", "name": "Recompute <margins>",
                   "about": "sale.order", "xml": None, "when": "2026-01-02, Alice", "code": "for o in records:\n    o.x = 1",
                   "new": True},
                  {"id": "ir_ui_view:2", "category": "edited", "kind": "View", "name": "sale.order.form", "about": "sale.order",
                   "xml": "sale.view_order_form", "when": "2026-01-04, Alice", "code": None, "new": False,
                   "update": "lost at the next update of sale"},
                  {"id": "module:acme_hr", "category": "modules", "kind": "In the code, not installed here", "name": "acme_hr",
                   "about": "", "xml": None, "when": "", "code": None, "new": False}],
        "enterprise": {"needed": [["stock_barcode", ["acme_stock_barcode"]]], "apps": ["documents"], "others": []},
        "groups": {**DATA, "held": [], "uses": {}, "findings": database.findings(DATA)}}


def test_the_report_of_a_database():
    page = report_html.render({}, report.summarize({}), None, None, None, [], [], {"groups": "<svg><g class='graph'></g></svg>"},
                              {"generated_at": "2026-12-08T10:00:00", "database": SCAN})
    part = page[page.index('<details class="part" id="dbonly">'):page.index('<details class="part" id="dbent">')]
    assert ('<h2>Database acme_prod: what is not in the code</h2><span class="psum">3 things not in the code '
            '(<span class="neg">+1 new</span> since its previous scan) · 1 holding Python code</span>') in part
    assert part.index("Python code stored in the database") < part.index("Views of the modules edited in the database")
    assert "<span class=tag>new</span><b>Recompute &lt;margins&gt;</b><pre>for o in records:" in part
    assert "<td class=\"src\">lost at the next update of sale</td>" in part and "<th>At the next update</th>" in part
    assert "none (made by hand)" in part and "In the code, not installed here" in part
    ent = page[page.index('id="dbent"'):page.index('id="dbgroups"')]
    assert "<td><code>stock_barcode</code></td><td>acme_stock_barcode</td>" in ent and "<code>documents</code>" in ent
    groups = page[page.index('id="dbgroups"'):]
    assert ('<span class="k risk">Risk</span><b>ACME / Sales Manager (old)</b> implies <b>Administration / Settings</b>: '
            'whoever is given it can change every setting, users and access rights included (1 user today).') in groups
    assert groups.index('class="k risk"') < groups.index('class="k noeffect"') < groups.index('class="k dup"')
    assert "11 groups (3 of your addons, 2 only in the database) · 3 internal users · 5 things to look at" in groups
    assert '<option value="sale.order">' in groups and '<option value="Chloé">' in groups
    data = json.loads(groups.split('<script type="application/json" id="gdata">')[1].split("</script>")[0])
    assert data["models"] == ["acme.zone", "sale.order"] and data["users"]["2"] == ["Bob", ["acme_sale.group_key_account"]]
    assert "(() => {" in page and "#dbgroups .gbox svg" in page  # the explorer, in its own function
    assert "+1 new</span>" in page and '<a href="#dbonly">1 new thing not in the code</a> in acme_prod' in page  # attention
    plain = report_html.render({}, report.summarize({}), None, None, None, [], [], {}, {"generated_at": "2026-12-08T10:00:00"})
    assert 'id="dbonly"' not in plain and "#dbgroups .gbox svg" not in plain and ".gfind" not in plain
    nothing = {**SCAN, "items": [], "enterprise": {"needed": [], "apps": [], "others": []}}
    alone = report_html.render({}, report.summarize({}), None, None, None, [], [], {}, {"generated_at": "x", "database": nothing})
    assert "everything comes from the code" in alone and "no enterprise module installed" in alone
    assert '<div class="split alone">' in alone and "No group of your addons nor made in the database: no graph" in alone


def test_structure_scans_the_database_then_makes_the_report(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(config, "load_config", lambda: {"profiles": {"19": {}}})
    monkeypatch.setattr(config, "addons_roots", lambda conf: [tmp_path])
    monkeypatch.setattr(config, "load_profile", lambda name, conf: {"name": name})
    monkeypatch.setattr(pg, "exists", lambda db: db == "prod")
    monkeypatch.setattr(codebase, "profile_of_addons", lambda conf, roots: calls.append("profile") or "19")
    monkeypatch.setattr(database, "scan", lambda db, name, profile, roots, out, with_code: calls.append(("scan", db, name, with_code)))
    monkeypatch.setattr(codebase, "analyse", lambda *args, **kwargs: calls.append(("report", args[3])))
    run = lambda db: codebase.structure(coverage_enabled=False, profile=None, standard_tests=False, force=False, changed=False,
                                        with_mutation=False, database_name=db, with_code=False, open_it=False)
    run("prod")
    assert calls == ["profile", ("scan", "prod", "19", False), ("report", "19")]
    calls.clear()
    with pytest.raises(typer.Exit):
        run("nope")
    assert calls == [] and "❌ No database 'nope'" in capsys.readouterr().out  # said before anything runs


def row(module, noupdate=False, name="", day="2026-01-05", who="Alice", **vals):
    return {"module": module, "xml": "x", "noupdate": noupdate, "name": name, "vals": vals, "day": day, "who": who, "tbl": "t"}


def test_the_records_of_the_modules_compared_with_the_code():
    assert database.same(None, "") and database.same(False, None) and database.same(" a ", "a") and database.same(["b", "a"], ["a", "b"])
    assert not database.same(0, None) and not database.same(1, 4) and not database.same(True, False)
    assert database.change_text("implies", ["base.group_user"], ["base.group_user", "account.group_account_invoice"]) == \
        "implies: + account.group_account_invoice"
    assert database.change_text("groups", ["a", "b"], ["a"]) == "groups: − b"
    assert database.change_text("interval_number", 1, 4) == "interval_number: 1 → 4"
    assert database.change_text("active", True, False) == "active: yes → no"
    assert database.change_text("domain", "[('a', '=', 1)]", "[(1, '=', 1)]") == "domain: \"[('a', '=', 1)]\" → \"[(1, '=', 1)]\""
    assert database.change_text("domain", "[\n    ('a', '=', 1)\n]", "[(1, '=', 1)]") == "domain: \"[ ('a', '=', 1) ]\" → \"[(1, '=', 1)]\""
    long = "\n".join(f"line_{n} = {n}" for n in range(20))
    assert database.change_text("code", long, long.replace("line_3 = 3", "line_3 = 4")) == "code: 2 lines changed"
    code = {("Record rule", "stock.stock_picking_rule"): row("stock", domain="[('company_id', 'in', company_ids)]", active=True),
            ("Scheduled action", "sale.send_invoice_cron"): row("sale", True, interval_number=1, active=False),
            ("Access right", "sale.access_sale_order"): row("sale", perm_unlink=False),
            ("Group", "acme_sale.group_assistant"): row("acme_sale", implies=["base.group_user"]),
            ("Menu", "hr.menu_root"): row("hr", active=True)}  # hr is not installed here
    here = {("Record rule", "stock.stock_picking_rule"): row("stock", domain="[(1, '=', 1)]", active=True),
            ("Scheduled action", "sale.send_invoice_cron"): row("sale", True, name="Send invoices", interval_number=1, active=True),
            ("Group", "acme_sale.group_assistant"): row("acme_sale", implies=["base.group_user", "made here: ACME / Billing"]),
            ("View", "acme_old.view_x"): row("acme_old", active=False)}  # its module is not in the code: not compared
    found = {i["xml"]: i for i in database.differences(here, code)}
    assert set(found) == {"stock.stock_picking_rule", "sale.send_invoice_cron", "acme_sale.group_assistant", "sale.access_sale_order"}
    assert found["stock.stock_picking_rule"]["what"] == "domain: \"[('company_id', 'in', company_ids)]\" → \"[(1, '=', 1)]\""
    assert found["stock.stock_picking_rule"]["update"].startswith("set back by the next update of stock")
    assert found["sale.send_invoice_cron"]["update"].startswith("kept: noupdate") and found["sale.send_invoice_cron"]["name"] == "Send invoices"
    assert found["acme_sale.group_assistant"]["what"] == "implies: + made here: ACME / Billing"
    assert found["sale.access_sale_order"]["what"] == "deleted in the database"  # sale is installed here: deleted
    assert found["stock.stock_picking_rule"]["when"] == "2026-01-05, Alice" and found["stock.stock_picking_rule"]["category"] == "changed"
    kinds = {k[0]: k for k in database.compared_kinds({"res_groups": {"name": "jsonb"}, "ir_rule": {}, "ir_ui_view": {},
                                                       "ir_ui_menu": {"name": "jsonb"}, "mail_template": {"subject": "jsonb"}})}
    assert set(kinds) == {"res.groups", "ir.rule", "ir.ui.view", "ir.ui.menu", "mail.template"}  # only the tables there
    assert kinds["mail.template"][5]["email_to"] == "NULL" and kinds["mail.template"][5]["subject"] == "(t.subject->>'en_US')"
    assert "split_part(t.action, ',', 1)" in kinds["ir.ui.menu"][5]["action"]  # a reference: its XML id, ids differ


def test_a_comparison_is_kept_until_the_next_one(tmp_path, monkeypatch):
    monkeypatch.setattr(odoo_db, "columns", lambda db: {})
    monkeypatch.setattr(odoo_db, "installed_modules", lambda db: {"base"})
    monkeypatch.setattr(odoo_db, "enterprise_modules", lambda db: [])
    monkeypatch.setattr(odoo_db, "rows", lambda db, sql: [{"latest_version": "19.0.1.3"}])
    monkeypatch.setattr(database, "made_in_database", lambda db, cols: [])
    monkeypatch.setattr(database, "edited_views", lambda db, cols: [])
    monkeypatch.setattr(database, "groups_of", lambda db, cols, custom, roots: {**DATA, "findings": []})
    monkeypatch.setattr(database, "profile_addons", lambda profile: {"base": None})
    differs = [{"id": "changed:stock.rule:Record rule", "category": "changed", "kind": "Record rule", "name": "r", "about": "",
                "xml": "stock.rule", "when": "", "code": None, "what": "domain: …", "update": "…"}]
    monkeypatch.setattr(database, "compare", lambda db, profile, roots, out, cols: [dict(i) for i in differs])
    scan = lambda with_code: database.scan("prod", "19", {}, [tmp_path], tmp_path, with_code)
    first = scan(True)
    assert first["compared"] and [i["new"] for i in first["items"]] == [False]  # a first comparison: nothing new
    second = scan(False)
    assert second["compared"] == first["compared"] and [i["xml"] for i in second["items"]] == ["stock.rule"]  # kept
    differs.append({**differs[0], "id": "changed:sale.cron:Scheduled action", "xml": "sale.cron"})
    third = scan(True)
    assert {i["xml"]: i["new"] for i in third["items"]} == {"stock.rule": False, "sale.cron": True}
    monkeypatch.setattr(database, "compare", lambda *args: None)  # the modules did not install: the last one kept
    assert [i["xml"] for i in scan(True)["items"]] == ["stock.rule", "sale.cron"]
    page = report_html._db_not_in_code(scan(False))
    assert "Records of the modules that differ from the code" in page and "Compared on " in page
    assert "<th>What differs</th>" in page and "<td>domain: …</td>" in page


def test_compare_needs_a_database(monkeypatch, capsys):
    monkeypatch.setattr(config, "load_config", lambda: {})
    monkeypatch.setattr(config, "addons_roots", lambda conf: [config.TOOLBOX_DIR])
    with pytest.raises(typer.Exit):
        codebase.structure(coverage_enabled=False, profile=None, standard_tests=False, force=False, changed=False,
                           with_mutation=False, database_name=None, with_code=True, open_it=False)
    assert "--compare needs -d <database>" in capsys.readouterr().out


def test_a_group_nobody_has_is_unused_only_when_nothing_uses_it(tmp_path, monkeypatch):
    # DATA: nobody has db:23; ACME / Billing is added: nobody has it, a view and the code use it
    groups = {**GROUPS, "acme_sale.group_billing": ["ACME / Billing", "code", []], "acme_sale.group_portal": ["ACME / Portal", "code", []]}
    data = {**DATA, "groups": groups, "held": ["acme_sale.group_portal"],  # portal users have it: not listed as users
            "uses": {"acme_sale.group_billing": ["1 view", "named in acme_sale/models/order.py"], "db:23": []}}
    found = database.findings(data)
    assert ["nobody", "acme_sale.group_billing", ["1 view", "named in acme_sale/models/order.py"]] in found
    assert [f for f in found if f[0] == "unused"] == [["unused", "db:23"]]
    assert not any("acme_sale.group_portal" in f[1:] for f in found)
    # what names a group in the code: whole names only, not the line defining it
    addon = tmp_path / "acme_sale"
    (addon / "security").mkdir(parents=True)
    (addon / "__manifest__.py").write_text("{'name': 'a'}")
    (addon / "order.py").write_text("if self.env.user.has_group('acme_sale.group_billing'): pass")
    (addon / "security" / "groups.xml").write_text('<record id="acme_sale.group_other" model="res.groups"/>\n'
                                                   '<button groups="base.group_user,!acme_sale.group_billing"/>')
    (addon / "notes.txt").write_text("acme_sale.group_other")  # not code
    names = ["acme_sale.group_billing", "acme_sale.group_bill", "acme_sale.group_other"]
    assert database.uses_in_code(names, [tmp_path]) == {
        "acme_sale.group_billing": ["acme_sale/order.py", "acme_sale/security/groups.xml"]}
    # in the database: every table pointing to a group, the views and the code naming it
    asked = []

    def rows(db, sql):
        asked.append(sql)
        if "pg_constraint" in sql:
            return [{"tbl": t, "col": c} for t, c in (("digest_tip", "group_id"), ("ir_model_access", "group_id"),
                                                      ("res_groups_implied_rel", "gid"), ("res_groups_implied_rel", "hid"))]
        if "UNION ALL" in sql:
            assert "res_groups_implied_rel.gid" not in sql  # what the group itself implies does not use it
            return [{"place": "ir_model_access.group_id", "gid": 7, "n": 2}, {"place": "digest_tip.group_id", "gid": 7, "n": 1},
                    {"place": "res_groups_implied_rel.hid", "gid": 8, "n": 1}]
        return [{"body": '<a groups="acme_sale.group_billing"/><b groups="acme_sale.group_billing"/>'}] if "ir_ui_view" in sql else []
    monkeypatch.setattr(odoo_db, "rows", rows)
    uses = database.group_uses("db", {"ir_ui_view": {"arch_db": "jsonb"}},
                               {"acme_sale.group_billing": 7, "db:8": 8, "acme_sale.group_bill": 9}, [tmp_path])
    assert uses == {"acme_sale.group_billing": ["2 access rights", "1 row of digest_tip", "named in 1 view",
                                                "named in acme_sale/order.py, acme_sale/security/groups.xml"],
                    "db:8": ["1 group implying it"], "acme_sale.group_bill": []}
    assert any("(t.arch_db->>'en_US') ~" in sql for sql in asked) and database.group_uses("db", {}, {}, []) == {}


def test_the_findings_of_the_groups_are_folded_by_kind():
    groups = {"g1": ["ACME / One", "db", []], "g2": ["ACME / <Two>", "db", []], "base.group_system": ["Settings", "std", []]}
    html = report_html._group_findings(
        [["unused", "g1"], ["risk", "g1", "base.group_system", 0], ["unused", "g2"], ["risk", "g2", "base.group_system", 2],
         ["nobody", "g2", ["2 menus"]]], groups)
    assert html.count("<details") == 1  # two risks: folded under their count; a kind found once, the unused: one line
    assert "2 groups imply an administrator group</summary>" in html and html.index("Risk") < html.index("Nobody has it") < html.index("Unused")
    assert "<b>ACME / &lt;Two&gt;</b>: 2 menus." in html
    assert "</span><b>ACME / One</b>, <b>ACME / &lt;Two&gt;</b>: nobody has them, and nothing was found using them" in html
    assert "(nobody has it today)" in html and "(2 users today)" in html
    # a scan of jsa 0.50 or older: its unused groups may be used by a view, they are not shown as unused
    old = {**SCAN, "groups": {**DATA, "findings": [["unused", "db:23"]]}}
    page = report_html._db_groups(old, None)
    assert "not said: scan this database again" in page and "nothing was found using" not in page and "to look at" not in page
    assert plural(1, "change") == "1 change" and plural(0, "change") == "0 changes"
    assert plural(2, "line matches", "lines match") == "2 lines match"


def test_remove_deletes_the_scan_too(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "TOOLBOX_DIR", tmp_path / "toolbox")
    monkeypatch.setattr(config, "ANALYSIS_DIR", tmp_path / "project" / "codebase_analysis")
    folders = [tmp_path / "toolbox" / "codebase_analysis" / "database", tmp_path / "project" / "codebase_analysis" / "database"]
    for folder in folders:
        folder.mkdir(parents=True)
        for name in ("prod.json", "prod_compare.log", "staging.json"):
            (folder / name).write_text("{}")
    dropped = []
    monkeypatch.setattr(pg, "exists", lambda db: db in ("prod", "other"))
    monkeypatch.setattr(pg, "drop_database", lambda db, data_dir: dropped.append(db))
    monkeypatch.setattr(databases.typer, "confirm", lambda question: False)
    databases.remove("prod", tmp_path)
    assert not dropped and (folders[0] / "prod.json").exists()  # cancelled: nothing deleted
    monkeypatch.setattr(databases.typer, "confirm", lambda question: True)
    databases.remove("prod", tmp_path)
    assert dropped == ["prod"] and [sorted(p.name for p in f.iterdir()) for f in folders] == [["staging.json"]] * 2
    assert "Its scan (jsa structure -d) is deleted too" in capsys.readouterr().out
    databases.remove("other", tmp_path)
    assert "scan" not in capsys.readouterr().out  # never scanned: nothing said
    assert not odoo_db.forget_scan("../database/staging") and (folders[0] / "staging.json").exists()
