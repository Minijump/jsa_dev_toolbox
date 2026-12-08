"""Reading an Odoo database with SQL, read only: what any feature or plugin may need (the db commands, the report)."""
import json
from dataclasses import dataclass, field

from . import pg

ENTERPRISE_LICENSE = "OEEL-1"
ENTERPRISE_QUERY = f"""
SELECT m.name, m.application, COALESCE(string_agg(d.name, ',' ORDER BY d.name), '')
  FROM ir_module_module m
  LEFT JOIN ir_module_module_dependency dep ON dep.name = m.name
  LEFT JOIN ir_module_module d ON d.id = dep.module_id AND d.state = 'installed'
                               AND COALESCE(d.license, '') != '{ENTERPRISE_LICENSE}'
 WHERE m.state = 'installed' AND m.license = '{ENTERPRISE_LICENSE}'
 GROUP BY m.name, m.application ORDER BY m.name;
"""


@dataclass
class EnterpriseModule:
    name: str
    application: bool = False
    needed_by: list[str] = field(default_factory=list)  # installed non-enterprise modules depending on it


def parse_enterprise(rows: str) -> list[EnterpriseModule]:
    modules = []
    for line in rows.splitlines():
        name, application, needed_by = line.split('|')
        modules.append(EnterpriseModule(name, application == 't', [n for n in needed_by.split(',') if n]))
    return modules


def enterprise_modules(db_name: str) -> list[EnterpriseModule]:
    """The Odoo enterprise modules installed (license OEEL-1), with the non-enterprise modules needing them."""
    return parse_enterprise(pg.psql(db_name, ENTERPRISE_QUERY))


def rows(db_name: str, sql: str) -> list[dict]:
    """The rows of a query, as dicts (one psql call: the query is turned into JSON by PostgreSQL)."""
    return json.loads(pg.psql(db_name, f"SELECT COALESCE(json_agg(q), '[]'::json) FROM ({sql}) q;") or "[]")


def columns(db_name: str) -> dict[str, dict[str, str]]:
    """{table: {column: type}} of the database: tables and columns differ between Odoo versions and modules."""
    found: dict[str, dict[str, str]] = {}
    for row in rows(db_name, "SELECT table_name AS t, column_name AS c, data_type AS d FROM information_schema.columns "
                             "WHERE table_schema = 'public'"):
        found.setdefault(row['t'], {})[row['c']] = row['d']
    return found


def installed_modules(db_name: str) -> set[str]:
    return {row['name'] for row in rows(db_name, "SELECT name FROM ir_module_module WHERE state = 'installed'")}
