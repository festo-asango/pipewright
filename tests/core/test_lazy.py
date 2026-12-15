import json
import subprocess
import sys
import textwrap

import pytest

from pipewright.core.errors import DuplicateError, PluginError
from pipewright.core.lazy import declare_components, lazy_exports
from pipewright.core.registry import LazyEntry, Registry


@pytest.fixture
def plugin_package(tmp_path, monkeypatch):
    """A throwaway package whose modules register into a fresh registry."""
    package = tmp_path / "lazyplug"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "shapes.py").write_text(
        textwrap.dedent(
            """
            from tests_registry import REG

            @REG.register("square", aliases=("box",))
            class Square:
                sides = 4

            @REG.register("triangle")
            class Triangle:
                sides = 3
            """
        )
    )
    (package / "broken.py").write_text("x = 1\n")
    (tmp_path / "tests_registry.py").write_text(
        "from pipewright.core.registry import Registry\nREG = Registry('shape')\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in ("lazyplug", "lazyplug.shapes", "lazyplug.broken", "tests_registry"):
        sys.modules.pop(name, None)
    import tests_registry

    yield tests_registry.REG
    for name in ("lazyplug", "lazyplug.shapes", "lazyplug.broken", "tests_registry"):
        sys.modules.pop(name, None)


class TestLazyRegistry:
    def test_loads_module_on_first_get(self, plugin_package):
        reg = plugin_package
        declare_components("lazyplug", reg, {"shapes": [("square", ("box",)), "triangle"]})
        assert "box" in reg and reg.names() == ["square", "triangle"]
        assert not reg.is_loaded("square")
        assert reg.module_of("triangle") == "lazyplug.shapes"
        assert "lazyplug.shapes" not in sys.modules
        assert reg.get("box").sides == 4
        assert reg.is_loaded("triangle")
        assert reg.module_of("square") == "lazyplug.shapes"

    def test_module_that_does_not_register(self, plugin_package):
        plugin_package.add_lazy("circle", "lazyplug.broken")
        with pytest.raises(PluginError, match="did not register"):
            plugin_package.get("circle")

    def test_missing_module(self, plugin_package):
        plugin_package.add_lazy("hexagon", "lazyplug.nope")
        with pytest.raises(PluginError, match="cannot load"):
            plugin_package.get("hexagon")

    def test_declaration_after_import_is_ignored(self, plugin_package):
        import lazyplug.shapes  # noqa: F401  registers eagerly

        plugin_package.add_lazy("square", "lazyplug.shapes", aliases=("box",))
        assert plugin_package.is_loaded("square")

    def test_duplicates_still_rejected(self):
        reg: Registry[object] = Registry("thing")
        reg.add("a", 1)
        with pytest.raises(DuplicateError):
            reg.add("a", 2)
        reg.add_lazy("b", "somewhere")
        reg.add("b", 3)  # upgrading a lazy entry is allowed
        assert reg.get("b") == 3

    def test_snapshot_keeps_loaded_entries(self, plugin_package):
        reg = plugin_package
        reg.declare("lazyplug.shapes", ["square", "triangle"])
        with reg.snapshot():
            reg.get("square")
        assert reg.is_loaded("square")
        assert reg.get("triangle").sides == 3

    def test_items_loads_everything(self, plugin_package):
        plugin_package.declare("lazyplug.shapes", ["square", "triangle"])
        assert [name for name, _ in plugin_package.items()] == ["square", "triangle"]
        assert not any(isinstance(v, LazyEntry) for v in plugin_package._entries.values())


class TestLazyExports:
    def test_getattr_and_dir(self, plugin_package):
        import lazyplug

        getattr_, dir_ = lazy_exports("lazyplug", {"Square": "shapes", "Tri": "shapes:Triangle"})
        assert getattr_("Tri").sides == 3
        assert lazyplug.Tri.sides == 3  # cached on the package
        assert "Square" in dir_()
        assert getattr_("broken").x == 1  # submodules stay reachable
        with pytest.raises(AttributeError):
            getattr_("Pentagon")


_CONSISTENCY_SCRIPT = """
import importlib, json, pkgutil, sys
from pipewright.core.registry import ALL_REGISTRIES, LazyEntry

package = importlib.import_module(sys.argv[1])
declared = {
    kind: {key: entry.module for key, entry in reg._entries.items() if isinstance(entry, LazyEntry)}
    for kind, reg in ALL_REGISTRIES.items()
}
for info in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
    importlib.import_module(info.name)
problems = []
for kind, reg in ALL_REGISTRIES.items():
    for key, entry in reg._entries.items():
        if isinstance(entry, LazyEntry):
            if entry.module.startswith(package.__name__ + "."):
                problems.append(f"{kind} {key!r} declared in {entry.module} but never registered")
            continue
        module = getattr(entry, "__module__", None) or type(entry).__module__
        if key not in declared[kind] and module.startswith(package.__name__ + "."):
            problems.append(f"{kind} {key!r} registered by {module} but not declared")
print(json.dumps(problems))
"""


@pytest.mark.parametrize(
    "package",
    ["pipewright.io", "pipewright.transforms", "pipewright.validate", "pipewright.report", "pipewright.expr.functions"],
)
def test_declarations_match_registrations(package):
    """Each package must declare exactly the components its modules register.

    Runs in a fresh interpreter so that no module is imported before the
    package's declarations execute.  Packages without an ``__init__`` (plain
    namespace packages) declare nothing yet and are skipped.
    """
    module = pytest.importorskip(package)
    if getattr(module, "__file__", None) is None:
        pytest.skip(f"{package} has no __init__ declaring its components")
    proc = subprocess.run(
        [sys.executable, "-c", _CONSISTENCY_SCRIPT, package], capture_output=True, text=True, timeout=120
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == []
