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
