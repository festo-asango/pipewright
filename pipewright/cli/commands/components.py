"""``pipewright components``: what can be used in pipelines, rules and expressions.

Registries may declare entries lazily (name plus defining module), so the
default listing only reads names, aliases and module paths and imports
nothing.  ``--details`` or naming a single component imports the defining
modules to show descriptions and configuration options.
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import logging
from typing import TYPE_CHECKING, Any

from ...core.errors import NotFoundError
from ...core.registry import ALL_REGISTRIES, Registry
from ...core.schema import Schema
from ...core.table import Table
from ..errors import ExitCode
from ..registry import command

if TYPE_CHECKING:
    from ..app import CliApp

log = logging.getLogger("pipewright.cli")

#: Packages whose import declares the built-in components of each kind.
COMPONENT_PACKAGES = ("pipewright.io", "pipewright.transforms", "pipewright.validate", "pipewright.sql", "pipewright.report", "pipewright.expr")
_PLURALS = {f"{kind}s": kind for kind in ALL_REGISTRIES}


def ensure_builtin_components() -> None:
    """Import the packages that declare built-in components (missing ones are skipped)."""
    for package in COMPONENT_PACKAGES:
        try:
            importlib.import_module(package)
        except ImportError as exc:
            log.debug("component package %s is not available: %s", package, exc)


def _kind(text: str) -> str:
    key = text.strip().lower().replace("-", "_")
    return _PLURALS.get(key, key)


def summary_line(obj: Any) -> str:
    """First sentence-ish line describing a component object."""
    description = getattr(obj, "description", None)
    if isinstance(description, str) and description.strip():
        return description.strip().splitlines()[0]
    doc = inspect.getdoc(obj if inspect.isclass(obj) or inspect.isroutine(obj) else type(obj)) or ""
    return doc.strip().splitlines()[0] if doc.strip() else ""


def describe_entry(kind: str, registry: Registry[Any], name: str, *, load: bool) -> dict[str, Any]:
    """Facts about one registry entry; ``load`` imports it for description and options."""
    entry: dict[str, Any] = {
        "kind": kind,
        "name": name,
        "aliases": registry.aliases_of(name),
        "module": registry.module_of(name),
        "loaded": registry.is_loaded(name),
    }
    if not load:
        return entry
    obj = registry.get(name)
    entry["loaded"] = True
    entry["description"] = summary_line(obj)
    if inspect.isclass(obj) and hasattr(obj, "option_names"):
        required, optional = obj.option_names()
        entry["required_options"] = required
        entry["optional_options"] = optional
    signature = getattr(obj, "signature", None)
    if callable(signature) and not inspect.isclass(obj):
        entry["signature"] = str(signature())
    elif inspect.isroutine(obj):
        entry["signature"] = f"{name}{inspect.signature(obj)}"
    return entry


@command("components", help="list registered sources, sinks, transforms, rules and functions", order=50)
def components_command(parser: argparse.ArgumentParser) -> Any:
    kinds = sorted(ALL_REGISTRIES)
    parser.add_argument("kind", nargs="?", type=_kind, choices=kinds, help=f"only this kind ({', '.join(kinds)})")
    parser.add_argument("name", nargs="?", help="show one component in detail")
    parser.add_argument("--filter", metavar="TEXT", help="only names containing TEXT")
    parser.add_argument("--details", action="store_true", help="import components to show descriptions and options")
    return run_components


def run_components(args: argparse.Namespace, app: "CliApp") -> int:
    ensure_builtin_components()
    kinds = [args.kind] if args.kind else sorted(ALL_REGISTRIES)
    if args.name:
        registry = ALL_REGISTRIES[kinds[0]]
        if args.name not in registry:
            raise NotFoundError(kinds[0], args.name, registry.names())
        _show_one(app, describe_entry(kinds[0], registry, registry.canonical_name(args.name), load=True))
        return ExitCode.OK
    needle = (args.filter or "").lower()
    entries = [
        describe_entry(kind, ALL_REGISTRIES[kind], name, load=args.details)
        for kind in kinds
        for name in ALL_REGISTRIES[kind].names()
        if needle in name
    ]
    if app.output.json_mode:
        app.output.json(entries)
        return ExitCode.OK
    if args.details:
        rows = [
            {"kind": e["kind"], "name": e["name"], "aliases": ", ".join(e["aliases"]), "description": e.get("description", "")}
            for e in entries
        ]
        schema = Schema.of(kind="string", name="string", aliases="string", description="string")
    else:
        rows = [{"kind": e["kind"], "name": e["name"], "aliases": ", ".join(e["aliases"]), "module": e["module"] or ""} for e in entries]
        schema = Schema.of(kind="string", name="string", aliases="string", module="string")
    app.output.table(Table(schema, rows), "text", max_width=60)
    return ExitCode.OK


def _show_one(app: "CliApp", entry: dict[str, Any]) -> None:
    if app.output.json_mode:
        app.output.json(entry)
        return
    pairs: list[tuple[str, Any]] = [("kind", entry["kind"]), ("module", entry["module"])]
    if entry["aliases"]:
        pairs.append(("aliases", ", ".join(entry["aliases"])))
    if entry.get("signature"):
        pairs.append(("signature", entry["signature"]))
    if "required_options" in entry:
        pairs.append(("required", ", ".join(entry["required_options"]) or "(none)"))
        pairs.append(("optional", ", ".join(entry["optional_options"]) or "(none)"))
    app.output.key_values(pairs, title=entry["name"])
    if entry.get("description"):
        app.output.print()
        app.output.print("  " + entry["description"])
