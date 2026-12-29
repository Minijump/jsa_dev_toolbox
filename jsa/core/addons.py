"""Odoo addons on disk: finding them, reading their manifest, their dependencies and whether their code changed."""
import ast
import hashlib
from pathlib import Path
from typing import Optional

import typer

IGNORED_FILES = {'__pycache__', '.pyc'}


def read_manifest(addon: Path) -> dict:
    parsed = ast.literal_eval((addon / "__manifest__.py").read_text(encoding='utf-8'))
    return parsed if isinstance(parsed, dict) else {}


def read_manifests(addons, warn: bool = True) -> dict[str, dict]:
    """{name: manifest} of the addons. One whose manifest cannot be read (a typo in it) is left out, with a warning
    when `warn`: Odoo cannot load it either."""
    manifests = {}
    for addon in addons:
        try:
            manifests[addon.name] = read_manifest(addon)
        except (ValueError, SyntaxError) as e:
            if warn:
                typer.echo(f"⚠️ {addon.name}: its __manifest__.py cannot be read ({e}): left out")
    return manifests


def find_addons(roots: list[Path]) -> list[Path]:
    """The addons (folders with a manifest) directly inside the given folders (those that exist)."""
    return [addon for root in roots if root.is_dir() for addon in sorted(root.iterdir(), key=lambda p: p.name)
            if addon.is_dir() and (addon / "__manifest__.py").exists()]


def files_digest(addon: Path, but: Optional[str] = None) -> str:
    """Changes when a file of the addon changes (`but`: a folder of the addon left out)."""
    h = hashlib.sha256()
    for f in sorted(addon.rglob('*')):
        if f.is_file() and not IGNORED_FILES & {f.suffix, *f.parts} and f.relative_to(addon).parts[0] != but:
            h.update(f.relative_to(addon).as_posix().encode() + b"\0" + f.read_bytes())
    return h.hexdigest()


def profile_addons(profile: dict) -> dict[str, Path]:
    """Every module of the profile's addons paths (+ odoo/addons, where 'base' lives). Like Odoo, the first folder
    having a module wins."""
    paths = [Path(p) for p in profile['addons_paths']] + [Path(profile['odoo_root']) / "odoo" / "addons"]
    found = {}
    for addon in find_addons(paths):
        found.setdefault(addon.name, addon)
    return found


def standard_depends(profile: dict) -> dict[str, list[str]]:
    """Direct dependencies of every module of the profile (see profile_addons)."""
    return {name: manifest.get('depends', [])
            for name, manifest in read_manifests(profile_addons(profile).values(), warn=False).items()}


def only_addons(profile: dict, custom, modules, folder: Path) -> dict:
    """The profile where Odoo sees, of the `custom` addons, only those of `modules`: to install the dependencies of an
    addon before testing it. Odoo installs an 'auto_install' addon by itself as soon as its dependencies are there:
    the addon to test could already be in that database, and Odoo 19 does not run the tests of an addon already
    installed. `folder` (made here) holds links to the custom addons to install."""
    found = profile_addons(profile)
    roots = {found[name].parent for name in custom if name in found}
    paths = [p for p in profile['addons_paths'] if Path(p) not in roots]
    wanted = [found[name] for name in modules if name in custom and name in found]
    if wanted:  # Odoo refuses an addons path holding no addon
        folder.mkdir(parents=True)
        for addon in wanted:
            (folder / addon.name).symlink_to(addon.resolve(), target_is_directory=True)
        paths.insert(0, str(folder))
    return {**profile, 'addons_paths': paths}


class DependencyGraph:
    def __init__(self, depends: dict[str, list[str]], custom=()):
        self.depends = depends  # {module: direct dependencies}, standard and custom modules
        self.custom = set(custom)

    def closure(self, modules) -> set[str]:
        """The modules and all their dependencies, recursively ('base' included: every module needs it)."""
        todo, seen = list(modules) + ["base"], set()
        while todo:
            module = todo.pop()
            if module not in seen:
                seen.add(module)
                todo.extend(self.depends.get(module, []))
        return seen

    def dependencies(self, module: str) -> frozenset[str]:
        """All the modules to install before `module`."""
        return frozenset(self.closure(self.depends.get(module, [])))
