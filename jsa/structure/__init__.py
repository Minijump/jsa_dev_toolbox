"""Structure of the custom codebase: dependency graph, lines of code, test coverage, and their report; the search
for the commit that broke a test; mutation testing (what the tests run without checking it)."""
import typer

from . import backfill, bisect, codebase, coverage_addon, mutation


def register(app: typer.Typer):
    for module in (codebase, coverage_addon, backfill, bisect, mutation):
        module.register(app)
