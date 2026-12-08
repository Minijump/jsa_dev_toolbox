"""jsa structure -d <db> (the user's request 2026-12-08): what a database holds that the code does not, its Odoo
enterprise modules, its groups and access rights (the explorer of the report). Read only: SQL, no Odoo run.

Made in the database = a record of one of the kinds of `made_here` with no XML id of a module: none (made by hand), or
one of MARKS (exported, imported, Studio). Also: the views of the code edited by hand (`arch_updated`: the next update
of their module puts the code's version back, unless their record is noupdate), the installed modules in no addons
path, the addons of the code not installed. Left out, Odoo makes them itself: website views (pages, edits of the
website builder), the fields of the analytic plans (x_planN_id), the view of the users' groups (base.user_groups_view).
The scan is saved in <analysis folder>/database/<db>.json; the report shows the last one made.
"""
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

import typer

from ..core import config, odoo_db
from ..core.addons import find_addons, profile_addons, read_manifests

MARKS = ("__export__", "__import__", "studio_customization")  # XML ids that are not of a module of the code
ADMIN_GROUPS = ("base.group_system", "base.group_erp_manager")  # their users change settings, users, access rights
GENERATED_VIEWS = ("base.user_groups_view",)  # rewritten by Odoo when the groups change
FOLDER = "database"
# the categories of the report, most to look at first: (key, title, why)
CATEGORIES = (
    ("code", "Python code stored in the database", "not in git, not reviewed, not tested"),
    ("studio", "Made with Studio", "breaks or is lost when what it changes moves in an upgrade"),
    ("edited", "Views of the modules edited in the database",
     "the next update of their module puts the code's version back (the edit is lost), unless their record is noupdate"),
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


def groups_of(db: str, cols: dict, custom: set[str]) -> dict:
    """The groups (name, origin, what they imply), the internal active users (the groups they were given), the access
    rights, the record rules and the number of menus of each group."""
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
    data = {'groups': groups, 'users': users, 'access': access, 'rules': rules, 'menus': menus}
    data['findings'] = findings(data)
    return data


def universal(domain: str) -> bool:
    """A rule domain letting every record through: [(1, '=', 1)], [], none."""
    return re.sub(r"[\s\"']", "", domain or "") in ("", "[]", "[(1,=,1)]", "None", "False")


def findings(data: dict) -> list[list]:
    """What looks wrong in the groups, for the report: ['risk', group, admin group, users] (a group made here or in the
    code implies an administrator group), ['dup', group, implied, through] (a link the others already give),
    ['noeffect', rule name, model, group, through group] (a record rule that never restricts: one of the user's group
    rules is enough for Odoo, and another one lets every record through), ['unused', group] (no user, access right,
    rule nor menu), ['db', [groups]] (made in the database)."""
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
    own_access = {a[1] for a in data['access']}
    own_rules = {g for r in data['rules'] for g in r[1]}
    for k in mine:
        if not users_of(k) and k not in own_access and k not in own_rules and not data['menus'].get(k):
            found.append(["unused", k])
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


def scan(db: str, profile_name: str, profile: dict, roots: list[Path], out_dir: Path) -> dict:
    """Reads the database (SQL only) and saves what the report shows; the items not in the previous scan of this
    database are `new`."""
    cols = odoo_db.columns(db)
    custom = read_manifests(find_addons(roots), warn=False)
    installed = odoo_db.installed_modules(db)
    items = (made_in_database(db, cols) + edited_views(db, cols)
             + module_items(installed, custom, set(profile_addons(profile))))
    previous = load(out_dir, db)
    before = {i['id'] for i in (previous or {}).get('items', [])}
    for item in items:
        item['new'] = previous is not None and item['id'] not in before
    enterprise = odoo_db.enterprise_modules(db)
    version = odoo_db.rows(db, "SELECT latest_version FROM ir_module_module WHERE name = 'base'")
    result = {'db': db, 'date': datetime.now().isoformat(timespec='seconds'),
              'previous': (previous or {}).get('date'), 'profile': profile_name,
              'odoo': (version[0]['latest_version'] or "").split(".")[0] if version else None,
              'items': items, 'groups': groups_of(db, cols, set(custom)),
              'enterprise': {'needed': [[m.name, m.needed_by] for m in enterprise if m.needed_by],
                             'apps': [m.name for m in enterprise if m.application and not m.needed_by],
                             'others': [m.name for m in enterprise if not m.application and not m.needed_by]}}
    folder(out_dir).mkdir(parents=True, exist_ok=True)
    (folder(out_dir) / f"{db}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    new = sum(1 for i in items if i['new'])
    code = sum(1 for i in items if i['category'] == 'code')
    typer.echo(f"🗄️ Database {db}: {len(items)} thing(s) not in the code" + (f" (+{new} new)" if new else "")
               + (f", {code} holding Python code" if code else "")
               + f", {len(result['groups']['findings'])} thing(s) to look at in the groups, "
               f"{sum(len(v) for v in result['enterprise'].values())} enterprise module(s)")
    return result
