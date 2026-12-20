"""jsa structure -d <db> (the user's request 2026-12-08): what a database holds that the code does not, its Odoo
enterprise modules, its groups and access rights (the explorer of the report). Read only: SQL, no Odoo run.

Made in the database = a record of one of the kinds of `made_here` with no XML id of a module: none (made by hand), or
one of MARKS (exported, imported, Studio). Also: the views of the code edited by hand (`arch_updated`: the next update
of their module puts the code's version back, unless their record is noupdate), the installed modules in no addons
path, the addons of the code not installed. Left out, Odoo makes them itself: website views (pages, edits of the
website builder), the fields of the analytic plans (x_planN_id), the view of the users' groups (base.user_groups_view).
The scan is saved in <analysis folder>/database/<db>.json; the report shows the last one made.

--compare (`compare`): the same modules are installed in a temporary database from the code checked out (no demo
data, minutes), and the records of the modules (`compared_kinds`, their values that matter) are compared by XML id:
those whose values differ, those deleted here. A noupdate record that differs was edited here, or its module changed
it since this database installed it (an update never puts it back); the others are set back by the next update of
their module, for the values its files give. The comparison is kept with the scan until the next --compare.
"""
import difflib
import tempfile
import uuid
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

import typer

from ..core import config, odoo, odoo_db, pg
from ..core.addons import find_addons, profile_addons, read_manifests
from ..core.ui import plural

MARKS = ("__export__", "__import__", "studio_customization")  # XML ids that are not of a module of the code
ADMIN_GROUPS = ("base.group_system", "base.group_erp_manager")  # their users change settings, users, access rights
GENERATED_VIEWS = ("base.user_groups_view",)  # rewritten by Odoo when the groups change
FOLDER = odoo_db.SCANS
# what points to a group, as the report names it: {table.column: one}; the other tables are named as they are
USES = {"ir_model_access.group_id": "access right", "rule_group_rel.group_id": "record rule",
        "ir_ui_menu_group_rel.gid": "menu", "ir_ui_view_group_rel.group_id": "view",
        "ir_act_window_group_rel.gid": "window action", "ir_act_server_group_rel.gid": "server action",
        "res_groups_report_rel.gid": "report", "ir_model_fields_group_rel.group_id": "field",
        "res_groups_users_rel.gid": "inactive user"}
CODE_FILES = (".py", ".xml", ".js", ".csv")  # where an addon can name a group
# the categories of the report, most to look at first: (key, title, why)
CATEGORIES = (
    ("code", "Python code stored in the database", "not in git, not reviewed, not tested"),
    ("studio", "Made with Studio", "breaks or is lost when what it changes moves in an upgrade"),
    ("edited", "Views of the modules edited in the database",
     "the next update of their module puts the code's version back (the edit is lost), unless their record is noupdate"),
    ("changed", "Records of the modules that differ from the code",
     "compared with a fresh install of the same modules from the code checked out (jsa structure -d <db> --compare); "
     "Odoo's settings change some of them (what Role / User implies, the groups of new users)"),
    ("fields", "Fields and models added in the database (not with Studio)", ""),
    ("security", "Security set in the database", "see the groups and access part"),
    ("ui", "Views, actions, menus, reports and templates made in the database", ""),
    ("modules", "Modules out of step with the code", ""),
)
SECURITY = ("res.groups", "ir.model.access", "ir.rule")


def marks_sql() -> str:
    return ", ".join(f"'{m}'" for m in MARKS)


def xml_id_join(model: str, alias: str) -> str:
    """The XML id of a record: one of a module first, those of MARKS only when it has no other."""
    return (f"LEFT JOIN LATERAL (SELECT module, name, noupdate FROM ir_model_data WHERE model = '{model}' "
            f"AND res_id = {alias}.id ORDER BY module IN ({marks_sql()}), id LIMIT 1) d ON true")


def made_here(cols: dict) -> list[tuple]:
    """The kinds of records looked at: (model, table, label, name, the model it is about, filter, Python code it holds),
    the last four as SQL on `t`; only those whose table exists (mail, base_automation are modules)."""
    # in parentheses: || and ->> have the same precedence in PostgreSQL
    text = lambda table, column: f"(t.{column}->>'en_US')" if cols.get(table, {}).get(column) == 'jsonb' else f"t.{column}"
    model_of = "(SELECT model FROM ir_model WHERE id = t.model_id)"
    views = "t.website_id IS NULL" if 'website_id' in cols.get('ir_ui_view', {}) else "TRUE"
    group_name = ("COALESCE((SELECT c.name->>'en_US' FROM {0} c WHERE c.id = t.{1}) || ' / ', '') || (t.name->>'en_US')"
                  .format(*(("res_groups_privilege", "privilege_id") if 'privilege_id' in cols.get('res_groups', {})
                            else ("ir_module_category", "category_id"))))
    kinds = [
        ("ir.actions.server", "ir_act_server", "Server action", text('ir_act_server', 'name'), model_of,
         "t.usage = 'ir_actions_server'", "CASE WHEN t.state = 'code' THEN t.code END"),
        ("ir.cron", "ir_cron", "Scheduled action", "t.cron_name",
         "(SELECT m.model FROM ir_act_server s JOIN ir_model m ON m.id = s.model_id WHERE s.id = t.ir_actions_server_id)",
         "TRUE", "(SELECT CASE WHEN s.state = 'code' THEN s.code END FROM ir_act_server s WHERE s.id = t.ir_actions_server_id)"),
        ("ir.ui.view", "ir_ui_view", "View", "t.name", "t.model", views, "NULL"),
        ("ir.model.fields", "ir_model_fields", "Field", "t.name || ' (' || t.ttype || ')'", "t.model",
         "t.state = 'manual' AND t.name !~ '^x_plan[0-9]+_id$'", "NULL"),
        ("ir.model", "ir_model", "Model", "t.model", "''", "t.state = 'manual'", "NULL"),
        ("res.groups", "res_groups", "Group", group_name, "''", "TRUE", "NULL"),
        ("ir.model.access", "ir_model_access", "Access right", "t.name", model_of, "TRUE", "NULL"),
        ("ir.rule", "ir_rule", "Record rule", "t.name", model_of, "TRUE", "NULL"),
        ("ir.actions.act_window", "ir_act_window", "Window action", text('ir_act_window', 'name'), "t.res_model", "TRUE", "NULL"),
        ("ir.actions.report", "ir_act_report_xml", "Report", text('ir_act_report_xml', 'name'), "t.model", "TRUE", "NULL"),
        ("ir.ui.menu", "ir_ui_menu", "Menu",
         f"COALESCE((SELECT p.name->>'en_US' FROM ir_ui_menu p WHERE p.id = t.parent_id) || ' / ', '') || {text('ir_ui_menu', 'name')}",
         "''", "TRUE", "NULL"),
    ]
    if 'base_automation' in cols:
        code = ("(SELECT string_agg(s.code, E'\\n\\n') FROM ir_act_server s WHERE s.base_automation_id = t.id AND "
                "s.state = 'code')" if 'base_automation_id' in cols.get('ir_act_server', {}) else "NULL")
        kinds.append(("base.automation", "base_automation", "Automated action", text('base_automation', 'name'),
                      model_of, "TRUE", code))
    if 'mail_template' in cols:
        kinds.append(("mail.template", "mail_template", "Mail template", text('mail_template', 'name'), "t.model", "TRUE", "NULL"))
    return [kind for kind in kinds if kind[1] in cols]


PERSON = "(SELECT p.name FROM res_users u JOIN res_partner p ON p.id = u.partner_id WHERE u.id = t.{0})"


def category(model: str, module: Optional[str], code: Optional[str]) -> str:
    if module == "studio_customization":
        return "studio"
    if code:
        return "code"
    if model in ("ir.model.fields", "ir.model"):
        return "fields"
    return "security" if model in SECURITY else "ui"


def made_in_database(db: str, cols: dict) -> list[dict]:
    items = []
    for model, table, label, name, about, where, code in made_here(cols):
        sql = (f"SELECT t.id, {name} AS name, {about} AS about, to_char(t.create_date, 'YYYY-MM-DD') AS day, "
               f"{PERSON.format('create_uid')} AS who, d.module, d.name AS xml, {code} AS code FROM {table} t "
               f"{xml_id_join(model, 't')} WHERE ({where}) AND (d.module IS NULL OR d.module IN ({marks_sql()}))")
        for row in odoo_db.rows(db, sql):
            items.append({'id': f"{table}:{row['id']}", 'category': category(model, row['module'], row['code']),
                          'kind': label, 'name': row['name'] or "", 'about': row['about'] or "",
                          'xml': f"{row['module']}.{row['xml']}" if row['module'] else None,
                          'when': ", ".join(x for x in (row['day'], row['who']) if x), 'code': row['code'] or None})
    return items


def edited_views(db: str, cols: dict) -> list[dict]:
    """Views of the code whose arch was edited by hand (Odoo's arch_updated)."""
    website = " AND t.website_id IS NULL" if 'website_id' in cols.get('ir_ui_view', {}) else ""
    sql = (f"SELECT t.id, t.name, t.model AS about, to_char(t.write_date, 'YYYY-MM-DD') AS day, "
           f"{PERSON.format('write_uid')} AS who, d.module, d.name AS xml, d.noupdate FROM ir_ui_view t "
           f"JOIN LATERAL (SELECT module, name, noupdate FROM ir_model_data WHERE model = 'ir.ui.view' AND res_id = t.id "
           f"AND module NOT IN ({marks_sql()}) ORDER BY id LIMIT 1) d ON true WHERE t.arch_updated{website}")
    return [{'id': f"ir_ui_view:{row['id']}", 'category': 'edited', 'kind': "View", 'name': row['name'] or "",
             'about': row['about'] or "", 'xml': f"{row['module']}.{row['xml']}",
             'when': ", ".join(x for x in (row['day'], row['who']) if x), 'code': None,
             'update': "kept (noupdate)" if row['noupdate'] else f"lost at the next update of {row['module']}"}
            for row in odoo_db.rows(db, sql) if f"{row['module']}.{row['xml']}" not in GENERATED_VIEWS]


def module_items(installed: set[str], custom: dict[str, dict], everywhere: set[str]) -> list[dict]:
    """Installed modules in no addons path (the database cannot run with this code), addons of the code not installed
    (code nobody runs here). `custom`: {addon: manifest} of the addons roots; `everywhere`: every module of the
    profile's addons paths."""
    lost = sorted(installed - everywhere - set(custom) - {"studio_customization"})
    unused = sorted(name for name, manifest in custom.items() if manifest.get('installable', True) and name not in installed)
    item = lambda name, kind: {'id': f"module:{name}", 'category': 'modules', 'kind': kind, 'name': name, 'about': "",
                               'xml': None, 'when': "", 'code': None}
    return [item(n, "Installed, in no addons path") for n in lost] + [item(n, "In the code, not installed here") for n in unused]


# ---------- groups and access ----------


def origin(module: Optional[str], custom: set[str]) -> str:
    """'code' (a custom addon), 'db' (made in the database: no XML id, or one of MARKS), 'std' (Odoo, other modules)."""
    if not module or module in MARKS:
        return "db"
    return "code" if module in custom else "std"


def closures(implied: dict[str, list[str]]) -> dict[str, set[str]]:
    """{group: the group and every group it implies, directly or not}."""
    found: dict[str, set[str]] = {}

    def of(key: str) -> set[str]:
        if key not in found:
            found[key] = {key}  # set before the recursion: a cycle stops here
            for other in implied.get(key, ()):
                found[key] |= of(other)
        return found[key]
    for key in implied:
        of(key)
    return found


def given(memberships: set[str], closure: dict[str, set[str]]) -> list[str]:
    """The groups a user was given: those no other of their groups implies (Odoo 17 also stores the implied ones)."""
    return sorted(g for g in memberships if not any(g in closure.get(h, {h}) for h in memberships if h != g))


def perms(row: dict) -> str:
    return "".join(letter for letter, key in zip("rwcd", ("perm_read", "perm_write", "perm_create", "perm_unlink"))
                   if row.get(key))


def named(names: list[str]) -> re.Pattern:
    """Finds the XML ids of groups in a text, whole: acme.group_a, not acme.group_ab."""
    return re.compile(r"(?<![\w.])(" + "|".join(re.escape(n) for n in sorted(names)) + r")(?!\w)")


def uses_in_code(names: list[str], roots: list[Path]) -> dict[str, list[str]]:
    """{group: the files of the addons naming it}: has_group(), groups="..." (not the line that defines it)."""
    found: dict[str, list[str]] = {}
    pattern = named(names)
    for addon in find_addons(roots):
        for path in sorted(p for p in addon.rglob("*") if p.suffix in CODE_FILES and p.is_file()):
            text = path.read_text(encoding="utf-8", errors="replace")
            for name in sorted({m.group(1) for m in pattern.finditer(text)
                                if not re.search(r"""\sid\s*=\s*["']$""", text[max(0, m.start() - 12):m.start()])}):
                found.setdefault(name, []).append(f"{addon.name}/{path.relative_to(addon).as_posix()}")
    return found


def group_uses(db: str, cols: dict, ids: dict[str, int], roots: list[Path]) -> dict[str, list[str]]:
    """{group: what still uses it, in words}, of the groups `ids` ({key: id}) nobody has: every table pointing to a
    group (foreign keys: access rights, menus, actions, dashboards...: a list by hand would miss some), the views,
    server actions and record rules naming it, the code of the addons."""
    found: dict[str, list[str]] = {key: [] for key in ids}
    if not ids:
        return found
    key_of, numbers = {i: key for key, i in ids.items()}, ", ".join(str(i) for i in ids.values())
    links = [link for link in odoo_db.rows(
        db, "SELECT c.conrelid::regclass::text AS tbl, quote_ident(a.attname) AS col FROM pg_constraint c JOIN "
            "pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] WHERE c.contype = 'f' AND "
            "c.confrelid = 'res_groups'::regclass AND array_length(c.conkey, 1) = 1 ORDER BY 1, 2")
             if (link['tbl'], link['col']) != ("res_groups_implied_rel", "gid")]  # what the group itself implies
    if links:
        for row in odoo_db.rows(db, " UNION ALL ".join(
                f"SELECT '{link['tbl']}.{link['col']}' AS place, {link['col']} AS gid, count(*) AS n FROM {link['tbl']} "
                f"WHERE {link['col']} IN ({numbers}) GROUP BY {link['col']}" for link in links)):
            table = row['place'].split(".")[0]
            found[key_of[row['gid']]].append(
                plural(row['n'], "group implying it", "groups implying it") if row['place'] == "res_groups_implied_rel.hid"
                else plural(row['n'], USES[row['place']]) if row['place'] in USES
                else plural(row['n'], f"row of {table}", f"rows of {table}"))
    names = [key for key in ids if not key.startswith("db:")]  # without XML id: nothing can name it
    if not names:
        return found
    pattern = "(^|[^A-Za-z0-9_.])(" + "|".join(re.escape(n) for n in sorted(names)) + ")([^A-Za-z0-9_]|$)"
    arch = "(t.arch_db->>'en_US')" if cols.get('ir_ui_view', {}).get('arch_db') == 'jsonb' else "t.arch_db"
    whole, counts = named(names), {}
    for label, table, text in (("view", "ir_ui_view", arch), ("server action", "ir_act_server", "t.code"),
                               ("record rule", "ir_rule", "t.domain_force")):
        for row in odoo_db.rows(db, f"SELECT {text} AS body FROM {table} t WHERE {text} ~ '{pattern}'"):
            for name in set(whole.findall(row['body'])):
                counts[name, label] = counts.get((name, label), 0) + 1
    for (name, label), n in counts.items():
        found[name].append(f"named in {plural(n, label)}")
    for name, files in uses_in_code(names, roots).items():
        more = len(files) - 2
        found[name].append("named in " + ", ".join(files[:2]) + (f" and {plural(more, 'other file')}" if more > 0 else ""))
    return found


def groups_of(db: str, cols: dict, custom: set[str], roots: list[Path]) -> dict:
    """The groups (name, origin, what they imply), the internal active users (the groups they were given), the access
    rights, the record rules and the number of menus of each group; of the groups made here or in the code: those an
    active user has (`held`, portal users included), and what still uses the others (`uses`)."""
    privilege = 'privilege_id' in cols.get('res_groups', {})
    table, column = ("res_groups_privilege", "privilege_id") if privilege else ("ir_module_category", "category_id")
    rows = odoo_db.rows(db, f"SELECT t.id, COALESCE((SELECT c.name->>'en_US' FROM {table} c WHERE c.id = t.{column}) "
                            f"|| ' / ', '') || (t.name->>'en_US') AS name, d.module, d.name AS xml FROM res_groups t "
                            f"{xml_id_join('res.groups', 't')}")
    key = {row['id']: f"{row['module']}.{row['xml']}" if row['module'] else f"db:{row['id']}" for row in rows}
    implied: dict[str, list[str]] = {key[row['id']]: [] for row in rows}
    for row in odoo_db.rows(db, "SELECT gid, hid FROM res_groups_implied_rel"):
        if row['gid'] in key and row['hid'] in key:
            implied[key[row['gid']]].append(key[row['hid']])
    groups = {key[row['id']]: [row['name'], origin(row['module'], custom), sorted(implied[key[row['id']]])] for row in rows}
    closure = closures(implied)
    internal = " AND NOT u.share" if 'share' in cols.get('res_users', {}) else ""
    names = {row['id']: row['name'] for row in odoo_db.rows(
        db, f"SELECT u.id, p.name FROM res_users u JOIN res_partner p ON p.id = u.partner_id WHERE u.active{internal}")}
    memberships: dict[int, set[str]] = {uid: set() for uid in names}
    for row in odoo_db.rows(db, "SELECT uid, gid FROM res_groups_users_rel"):
        if row['uid'] in memberships and row['gid'] in key:
            memberships[row['uid']].add(key[row['gid']])
    users = {str(uid): [names[uid], given(memberships[uid], closure)] for uid in sorted(names, key=lambda u: names[u])}
    access = [[row['model'], key.get(row['group_id']), perms(row), row['name'], origin(row['module'], custom)]
              for row in odoo_db.rows(db, "SELECT m.model, t.group_id, t.perm_read, t.perm_write, t.perm_create, "
                                          "t.perm_unlink, t.name, d.module FROM ir_model_access t JOIN ir_model m ON "
                                          f"m.id = t.model_id {xml_id_join('ir.model.access', 't')} WHERE t.active "
                                          "ORDER BY m.model, t.id")]
    rules = [[row['model'], [key[g] for g in row['groups'] if g in key], row['domain'] or "", row['name'] or "",
              origin(row['module'], custom), perms(row)]
             for row in odoo_db.rows(db, "SELECT m.model, t.domain_force AS domain, t.name, t.perm_read, t.perm_write, "
                                         "t.perm_create, t.perm_unlink, d.module, ARRAY(SELECT group_id FROM rule_group_rel "
                                         "WHERE rule_group_id = t.id ORDER BY group_id) AS groups FROM ir_rule t JOIN "
                                         f"ir_model m ON m.id = t.model_id {xml_id_join('ir.rule', 't')} WHERE t.active "
                                         "ORDER BY m.model, t.id")]
    menus = {key[row['gid']]: row['n'] for row in odoo_db.rows(
        db, "SELECT gid, count(*) AS n FROM ir_ui_menu_group_rel GROUP BY gid") if row['gid'] in key}
    held = set()
    for row in odoo_db.rows(db, "SELECT DISTINCT r.gid FROM res_groups_users_rel r JOIN res_users u ON u.id = r.uid "
                                "WHERE u.active"):
        held |= closure.get(key.get(row['gid']), set())
    mine = {k: i for i, k in key.items() if groups[k][1] != "std"}
    data = {'groups': groups, 'users': users, 'access': access, 'rules': rules, 'menus': menus,
            'held': sorted(held & mine.keys()),
            'uses': group_uses(db, cols, {k: i for k, i in mine.items() if k not in held}, roots)}
    data['findings'] = findings(data)
    return data


def universal(domain: str) -> bool:
    """A rule domain letting every record through: [(1, '=', 1)], [], none."""
    return re.sub(r"[\s\"']", "", domain or "") in ("", "[]", "[(1,=,1)]", "None", "False")


def findings(data: dict) -> list[list]:
    """What looks wrong in the groups, for the report: ['risk', group, admin group, users] (a group made here or in the
    code implies an administrator group), ['dup', group, implied, through] (a link the others already give),
    ['noeffect', rule name, model, group, through group] (a record rule that never restricts: one of the user's group
    rules is enough for Odoo, and another one lets every record through), ['nobody', group, [uses]] (no active user
    has it, but something uses it: removing it would break that), ['unused', group] (nobody has it, nothing found
    using it), ['db', [groups]] (made in the database)."""
    groups = data['groups']
    implied = {k: g[2] for k, g in groups.items()}
    closure = closures(implied)
    users_of = lambda k: sum(1 for _, given_ in data['users'].values() if any(k in closure.get(g, {g}) for g in given_))
    mine = sorted(k for k, g in groups.items() if g[1] != "std")
    found = []
    for k in mine:
        admin = [a for a in ADMIN_GROUPS if a in closure[k]]
        if admin:
            found.append(["risk", k, admin[0], users_of(k)])
    for k in mine:
        for b in implied[k]:
            through = [c for c in implied[k] if c != b and b in closure.get(c, ())]
            if through:
                found.append(["dup", k, b, through[0]])
    for rule in data['rules']:
        model, rule_groups, domain, name, _, rights = rule
        if not rule_groups or universal(domain):
            continue
        opening = [(h, other) for other in data['rules'] if other is not rule and other[0] == model and other[1]
                   and universal(other[2]) and set(rights) <= set(other[5]) for h in other[1]]
        cover = lambda g: next((h for h, _ in opening if h in closure.get(g, {g})), None)
        if all(cover(g) for g in rule_groups):
            found.append(["noeffect", name, model, rule_groups[0], cover(rule_groups[0])])
    for k in mine:
        if k not in data.get('held', ()) and not users_of(k):
            uses = data.get('uses', {}).get(k)
            found.append(["nobody", k, uses] if uses else ["unused", k])
    made = [k for k in mine if groups[k][1] == "db"]
    if made:
        found.append(["db", made])
    return found


def dot_label(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def groups_dot(data: dict) -> Optional[str]:
    """The groups of the code and those made in the database, with the groups directly linked to them; None when
    there is none (the explorer still answers about every group)."""
    groups = data['groups']
    mine = {k for k, g in groups.items() if g[1] != "std"}
    if not mine:
        return None
    nodes = mine | {i for k in mine for i in groups[k][2]} | {k for k, g in groups.items() if mine & set(g[2])}
    dup = {(f[1], f[2]) for f in data['findings'] if f[0] == "dup"}
    lines = ["digraph groups {", '  rankdir=TB; bgcolor="transparent"; nodesep=0.25; ranksep=0.45;',
             '  node [shape=box, style="rounded", fontname="Helvetica", fontsize=11, height=0.32];', "  edge [arrowsize=0.6];"]
    for k in sorted(nodes):
        lines.append(f'  "{dot_label(k)}" [label="{dot_label(groups[k][0])}", class="{groups[k][1]}"];')
    for k in sorted(nodes):
        for i in groups[k][2]:
            if i in nodes:
                css = "dup" if (k, i) in dup else "risk" if k in mine and i in ADMIN_GROUPS else ""
                lines.append(f'  "{dot_label(k)}" -> "{dot_label(i)}"' + (f' [class="{css}"]' if css else "") + ";")
    lines.append("}")
    return "\n".join(lines)


# ---------- --compare: the records of the modules, against a fresh install of the code ----------


def xml_id_of(model: str, ident: str, made_here: str) -> str:
    """SQL: the XML id of a related record, so that two databases compare (their ids differ); `made_here` when it has
    none (made in this database)."""
    return (f"COALESCE((SELECT x.module || '.' || x.name FROM ir_model_data x WHERE x.model = {model} AND "
            f"x.res_id = {ident} AND x.module NOT IN ({marks_sql()}) ORDER BY x.id LIMIT 1), {made_here})")


def compared_kinds(cols: dict) -> list[tuple]:
    """The records of the modules compared with a fresh install: (model, table, label, name, filter, {value: SQL}),
    only their values that matter (not dates, counters, computed ones); those whose table exists."""
    text = lambda table, column: (f"(t.{column}->>'en_US')" if cols.get(table, {}).get(column) == 'jsonb'
                                  else f"t.{column}" if column in cols.get(table, {}) else "NULL")
    group = lambda ident: xml_id_of("'res.groups'", ident,
                                    f"'made here: ' || (SELECT g.name->>'en_US' FROM res_groups g WHERE g.id = {ident})")
    groups = lambda rel, own, other: f"ARRAY(SELECT {group('r.' + other)} FROM {rel} r WHERE r.{own} = t.id ORDER BY 1)"
    perms = {p: f"t.{p}" for p in ("perm_read", "perm_write", "perm_create", "perm_unlink")}
    views = "t.website_id IS NULL" if 'website_id' in cols.get('ir_ui_view', {}) else "TRUE"
    action = ("CASE WHEN t.action IS NULL THEN NULL ELSE " + xml_id_of(
        "split_part(t.action, ',', 1)", "NULLIF(split_part(t.action, ',', 2), '')::int", "t.action") + " END")
    kinds = [
        ("res.groups", "res_groups", "Group", text('res_groups', 'name'), "TRUE",
         {"name": text('res_groups', 'name'), "implies": groups("res_groups_implied_rel", "gid", "hid")}),
        ("ir.model.access", "ir_model_access", "Access right", "t.name", "TRUE",
         {**perms, "active": "t.active", "group": f"CASE WHEN t.group_id IS NULL THEN NULL ELSE {group('t.group_id')} END"}),
        ("ir.rule", "ir_rule", "Record rule", "t.name", "TRUE",
         {**perms, "active": "t.active", "domain": "t.domain_force",
          "groups": groups("rule_group_rel", "rule_group_id", "group_id")}),
        ("ir.ui.view", "ir_ui_view", "View", "t.name", views,
         {"active": "t.active", "priority": "t.priority", "mode": "t.mode",
          "inherits": "CASE WHEN t.inherit_id IS NULL THEN NULL ELSE "
                      + xml_id_of("'ir.ui.view'", "t.inherit_id", "'made here'") + " END"}),
        ("ir.ui.menu", "ir_ui_menu", "Menu", text('ir_ui_menu', 'name'), "TRUE",
         {"active": "t.active", "sequence": "t.sequence", "action": action,
          "parent": "CASE WHEN t.parent_id IS NULL THEN NULL ELSE " + xml_id_of("'ir.ui.menu'", "t.parent_id", "'made here'") + " END",
          "groups": groups("ir_ui_menu_group_rel", "menu_id", "gid")}),
        ("ir.actions.act_window", "ir_act_window", "Window action", text('ir_act_window', 'name'), "TRUE",
         {"domain": "t.domain", "context": "t.context", "view_mode": "t.view_mode",
          "groups": groups("ir_act_window_group_rel", "act_id", "gid")}),
        ("ir.actions.server", "ir_act_server", "Server action", text('ir_act_server', 'name'), "t.usage = 'ir_actions_server'",
         {"state": "t.state", "code": "t.code"}),
        ("ir.cron", "ir_cron", "Scheduled action", "t.cron_name", "TRUE",
         {"active": "t.active", "interval_number": "t.interval_number", "interval_type": "t.interval_type",
          "code": "(SELECT s.code FROM ir_act_server s WHERE s.id = t.ir_actions_server_id)"}),
        ("mail.template", "mail_template", "Mail template", text('mail_template', 'name'), "TRUE",
         {"subject": text('mail_template', 'subject'), "body": text('mail_template', 'body_html'),
          "email_from": text('mail_template', 'email_from'), "email_to": text('mail_template', 'email_to'),
          "partner_to": text('mail_template', 'partner_to'), "active": text('mail_template', 'active')}),
        ("base.automation", "base_automation", "Automated action", text('base_automation', 'name'), "TRUE",
         {"active": text('base_automation', 'active'), "trigger": text('base_automation', 'trigger'),
          "domain": text('base_automation', 'filter_domain')}),
    ]
    return [kind for kind in kinds if kind[1] in cols]


def module_records(db: str, cols: dict) -> dict[tuple, dict]:
    """{(label, XML id): its module, noupdate, name, values, last change} of the records of the modules."""
    found: dict[tuple, dict] = {}
    for model, table, label, name, where, fields in compared_kinds(cols):
        values = "json_build_object(" + ", ".join(f"'{key}', {sql}" for key, sql in fields.items()) + ")"
        sql = (f"SELECT d.module, d.name AS xml, d.noupdate, {name} AS name, {values} AS vals, "
               f"to_char(t.write_date, 'YYYY-MM-DD') AS day, {PERSON.format('write_uid')} AS who, '{table}' AS tbl "
               f"FROM {table} t JOIN ir_model_data d ON d.model = '{model}' AND d.res_id = t.id "
               f"AND d.module NOT IN ({marks_sql()}) WHERE {where} ORDER BY d.id")
        for row in odoo_db.rows(db, sql):
            found.setdefault((label, f"{row['module']}.{row['xml']}"), row)
    return found


def same(a, b) -> bool:
    """Two values equal as Odoo uses them: none and empty alike, text without its outer spaces, lists as sets."""
    if isinstance(a, list) or isinstance(b, list):
        return sorted(a or []) == sorted(b or [])
    blank = lambda v: v in (None, "", False) if not isinstance(v, (int, float)) or isinstance(v, bool) else False
    if blank(a) and blank(b):
        return True
    return (a.strip() if isinstance(a, str) else a) == (b.strip() if isinstance(b, str) else b)


def change_text(field: str, code, here) -> str:
    """'implies: + Billing', "interval_number: 1 → 4", the text as one line when short, else how many lines changed
    ('code: 3 lines changed')."""
    if isinstance(code, list) or isinstance(here, list):
        added, removed = sorted(set(here or []) - set(code or [])), sorted(set(code or []) - set(here or []))
        return f"{field}: " + "; ".join(([f"+ {', '.join(added)}"] if added else []) + ([f"− {', '.join(removed)}"] if removed else []))
    if isinstance(code, str) and isinstance(here, str):
        short = lambda text: " ".join(text.split())  # a domain written on several lines in the code
        if max(len(short(code)), len(short(here))) > 200:
            changed = sum(1 for line in difflib.ndiff(code.splitlines(), here.splitlines()) if line[:1] in "+-")
            return f"{field}: {plural(changed, 'line')} changed"
        code, here = short(code), short(here)
    show = lambda v: "yes" if v is True else "no" if v is False else "none" if v in (None, "") else repr(v) if isinstance(v, str) else str(v)
    return f"{field}: {show(code)} → {show(here)}"


def differences(here: dict, code: dict) -> list[dict]:
    """The records of the modules whose values differ from the code, and those deleted here (only of the modules of
    the fresh install: those in the code)."""
    modules = {row['module'] for row in code.values()}
    items = []
    for key, mine in sorted(here.items()):
        theirs = code.get(key)
        if theirs is None or mine['module'] not in modules:
            continue  # no longer in the code, or its module is not in it: not compared
        changes = [change_text(field, theirs['vals'].get(field), value) for field, value in mine['vals'].items()
                   if not same(theirs['vals'].get(field), value)]
        if changes:
            items.append({'id': f"changed:{key[1]}:{key[0]}", 'category': 'changed', 'kind': key[0], 'name': mine['name'] or "",
                          'about': "", 'xml': key[1], 'when': ", ".join(x for x in (mine['day'], mine['who']) if x),
                          'code': None, 'what': "; ".join(changes),
                          'update': ("kept: noupdate (edited here, or changed in the code since it was installed)"
                                     if mine['noupdate'] else f"set back by the next update of {mine['module']}, "
                                                              "for the values its files give")})
    for key, theirs in sorted(code.items()):
        if key not in here and any(row['module'] == theirs['module'] for row in here.values()):
            items.append({'id': f"changed:{key[1]}:{key[0]}", 'category': 'changed', 'kind': key[0], 'name': theirs['name'] or "",
                          'about': "", 'xml': key[1], 'when': "", 'code': None, 'what': "deleted in the database",
                          'update': "kept: noupdate" if theirs['noupdate'] else f"may come back at the next update of {theirs['module']}"})
    return items


def compare(db: str, profile: dict, roots: list[Path], out_dir: Path, cols: dict) -> Optional[list[dict]]:
    """The same modules installed in a temporary database from the code (no demo data), then compared; None when
    they could not be installed (said why; Odoo's log next to the scan)."""
    available = set(profile_addons(profile)) | {a.name for a in find_addons(roots)}
    modules = sorted(odoo_db.installed_modules(db) & available)
    log = folder(out_dir) / f"{db}_compare.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("", encoding="utf-8")
    fresh = f"{profile['db_prefix']}_ref_{uuid.uuid4().hex[:6]}"
    typer.echo(f"🧪 {db}: the {len(modules)} modules installed in a fresh database from the code, to compare "
               f"(no demo data; Odoo log: {log})")
    with tempfile.TemporaryDirectory(prefix="jsa_compare_") as tmp:
        try:
            pg.createdb(fresh)
            info = odoo.install(profile, fresh, modules, Path(tmp), log, f"{db}: the same modules, from the code",
                                odoo_args=odoo.demo_arguments(profile, False))
            if info.failed:
                typer.echo(f"⚠️ {db}: not compared, the modules do not install from the code ({info.culprit or 'see ' + str(log)})")
                return None
            return differences(module_records(db, cols), module_records(fresh, odoo_db.columns(fresh)))
        finally:
            pg.drop_database(fresh, Path(tmp), check=False)


# ---------- the scan ----------


def folder(out_dir: Path) -> Path:
    return out_dir / FOLDER


def load(out_dir: Path, db: str) -> Optional[dict]:
    try:
        return json.loads((folder(out_dir) / f"{db}.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def last_scan(out_dir: Path) -> Optional[dict]:
    """The last database scanned (the report shows it until another one is)."""
    scans = []
    for path in folder(out_dir).glob("*.json"):
        try:
            scans.append(json.loads(path.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            continue
    return max(scans, key=lambda s: s.get('date', ''), default=None)


def scan(db: str, profile_name: str, profile: dict, roots: list[Path], out_dir: Path, with_code: bool = False) -> dict:
    """Reads the database (SQL only) and saves what the report shows; the items not in the previous scan of this
    database are `new`. `with_code`: also compare the records of the modules with a fresh install (--compare);
    without it, the comparison of the previous scan is kept, with its date."""
    cols = odoo_db.columns(db)
    custom = read_manifests(find_addons(roots), warn=False)
    installed = odoo_db.installed_modules(db)
    items = (made_in_database(db, cols) + edited_views(db, cols)
             + module_items(installed, custom, set(profile_addons(profile))))
    previous = load(out_dir, db)
    before = {i['id'] for i in (previous or {}).get('items', [])}
    for item in items:
        item['new'] = previous is not None and item['id'] not in before
    compared = (previous or {}).get('compared')
    kept = [i for i in (previous or {}).get('items', []) if i['category'] == 'changed']
    if with_code:
        found = compare(db, profile, roots, out_dir, cols)
        if found is not None:
            for item in found:  # new when the previous scan had a comparison without it
                item['new'] = compared is not None and item['id'] not in before
            kept, compared = found, datetime.now().isoformat(timespec='seconds')
    items += [{**i, 'new': i['new'] if with_code else False} for i in kept]
    enterprise = odoo_db.enterprise_modules(db)
    version = odoo_db.rows(db, "SELECT latest_version FROM ir_module_module WHERE name = 'base'")
    result = {'db': db, 'date': datetime.now().isoformat(timespec='seconds'), 'compared': compared,
              'previous': (previous or {}).get('date'), 'profile': profile_name,
              'odoo': (version[0]['latest_version'] or "").split(".")[0] if version else None,
              'items': items, 'groups': groups_of(db, cols, set(custom), roots),
              'enterprise': {'needed': [[m.name, m.needed_by] for m in enterprise if m.needed_by],
                             'apps': [m.name for m in enterprise if m.application and not m.needed_by],
                             'others': [m.name for m in enterprise if not m.application and not m.needed_by]}}
    folder(out_dir).mkdir(parents=True, exist_ok=True)
    (folder(out_dir) / f"{db}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    new = sum(1 for i in items if i['new'])
    code = sum(1 for i in items if i['category'] == 'code')
    differ = sum(1 for i in items if i['category'] == 'changed')
    typer.echo(f"🗄️ Database {db}: {len(items) - differ} thing(s) not in the code" + (f" (+{new} new)" if new else "")
               + (f", {code} holding Python code" if code else "")
               + (f", {differ} record(s) of the modules differing from the code" if differ else "")
               + f", {len(result['groups']['findings'])} thing(s) to look at in the groups, "
               f"{sum(len(v) for v in result['enterprise'].values())} enterprise module(s)")
    return result
