"""Building transforms from configuration dictionaries."""

from __future__ import annotations

import inspect
from typing import Any, Mapping, Sequence

from ..core.errors import ConfigError
from ..core.interfaces import MultiInputTransform, Transform
from ..core.registry import TRANSFORMS


def build_transform(spec: Any, **overrides: Any) -> Transform:
    """Create a transform from a config mapping, a type name or an instance.

    ``{"type": "filter", "where": "amount > 0"}`` looks up ``filter`` in
    :data:`~pipewright.core.registry.TRANSFORMS` and calls its
    ``from_options``.  Options may also be nested under an ``options`` key.
    Keyword ``overrides`` replace options from ``spec``.
    """
    if isinstance(spec, Transform):
        if overrides:
            raise ConfigError("options cannot be overridden on an already constructed transform")
        return spec
    if isinstance(spec, str):
        options: dict[str, Any] = {"type": spec}
    elif isinstance(spec, Mapping):
        options = dict(spec)
    else:
        raise ConfigError(
            f"a transform must be configured with a mapping or a type name, got {type(spec).__name__}",
            details={"spec": repr(spec)},
        )
    nested = options.pop("options", None)
    if nested is not None:
        if not isinstance(nested, Mapping):
            raise ConfigError("transform 'options' must be a mapping", details={"options": repr(nested)})
        options = {**nested, **options}
    options.update(overrides)
    type_name = options.pop("type", None)
    if not isinstance(type_name, str) or not type_name.strip():
        raise ConfigError("transform configuration needs a 'type'", details={"keys": sorted(options)})
    cls = TRANSFORMS.get(type_name)
    transform = cls.from_options(options)
    if not isinstance(transform, Transform):
        raise ConfigError(f"registered transform {type_name!r} did not produce a Transform")
    return transform


def build_transforms(specs: Sequence[Any]) -> list[Transform]:
    """Build every entry of a list, adding the position to configuration errors."""
    if isinstance(specs, (str, Mapping)):
        raise ConfigError("expected a list of transform configurations")
    result = []
    for position, spec in enumerate(specs):
        try:
            result.append(build_transform(spec))
        except ConfigError as exc:
            raise exc.with_details(position=position)
    return result


def transform_names() -> list[str]:
    """Canonical names of every registered transform."""
    return TRANSFORMS.names()


def describe_transform_type(name: str) -> dict[str, Any]:
    """Summary of a registered transform type: options, aliases and docs."""
    cls = TRANSFORMS.get(name)
    canonical = TRANSFORMS.canonical_name(name)
    required, optional = cls.option_names()
    signature = inspect.signature(cls.__init__)
    defaults = {
        param: signature.parameters[param].default
        for param in optional
        if isinstance(signature.parameters[param].default, (str, int, float, bool, type(None), tuple))
    }
    doc = inspect.getdoc(cls) or ""
    info: dict[str, Any] = {
        "name": canonical,
        "aliases": TRANSFORMS.aliases_of(canonical),
        "summary": doc.split("\n\n", 1)[0].replace("\n", " "),
        "required": required,
        "optional": optional,
        "defaults": defaults,
        "multi_input": issubclass(cls, MultiInputTransform),
    }
    if info["multi_input"]:
        info["inputs"] = list(cls.inputs)
    return info
