"""Scalar function library for expressions.

Importing this package declares every built-in function in
:data:`pipewright.core.registry.FUNCTIONS`; the module implementing a function
is imported the first time the function is resolved, so expressions that only
use arithmetic never load the date or hashing helpers.  Functions are grouped
by module: :mod:`.strings`, :mod:`.numeric`, :mod:`.temporal`,
:mod:`.conditional`, :mod:`.conversion`, :mod:`.collection` and
:mod:`.hashing`.
"""

from __future__ import annotations

from ...core.lazy import declare_components
from ...core.registry import FUNCTIONS
from .base import Param, ScalarFunction, from_callable, resolve, scalar

declare_components(
    __name__,
    FUNCTIONS,
    {
        "collection": [
            ("len", ("size", "cardinality")),
            "array_length",
            "element_at",
            "array_contains",
            "array_join",
            "array_slice",
            "array_distinct",
            "array_sort",
            "array_min",
            "array_max",
            "array_sum",
            "array_avg",
            "array_position",
            "array_remove",
            "array_append",
            "flatten",
            "map_from_entries",
            ("keys", ("map_keys",)),
            ("values", ("map_values",)),
            "map_get",
            ("json_get", ("json_extract",)),
            ("parse_json", ("json_parse",)),
            "to_json",
        ],
        "conditional": [
            "coalesce",
            ("if", ("iif",)),
            ("ifnull", ("nvl",)),
            "nvl2",
            "nullif",
        ],
        "conversion": [
            "typeof",
            ("to_int", ("to_integer",)),
            ("to_float", ("to_double",)),
            ("to_decimal", ("to_number",)),
            ("to_string", ("to_str", "to_char")),
            ("to_bool", ("to_boolean",)),
            "to_date",
            "is_number",
            "is_date",
        ],
        "hashing": [
            "md5",
            "sha1",
            ("sha256", ("sha2",)),
            "sha512",
            "crc32",
            ("hash", ("fingerprint",)),
            ("to_base64", ("base64_encode",)),
            ("from_base64", ("base64_decode",)),
            ("to_hex", ("hex",)),
        ],
        "numeric": [
            "abs",
            "round",
            "floor",
            ("ceil", ("ceiling",)),
            ("trunc", ("truncate",)),
            "sqrt",
            ("pow", ("power",)),
            "exp",
            "ln",
            "log",
            "log10",
            "sign",
            "mod",
            "div",
            "greatest",
            "least",
            "clamp",
            "sin",
            "cos",
            "tan",
            "atan",
            "asin",
            "acos",
            "degrees",
            "radians",
            "atan2",
            "cbrt",
            "width_bucket",
            "pi",
            ("random", ("rand",)),
        ],
        "strings": [
            ("upper", ("ucase",)),
            ("lower", ("lcase",)),
            ("trim", ("btrim",)),
            "ltrim",
            "rtrim",
            ("substr", ("substring",)),
            "left",
            "right",
            "replace",
            "split",
            "split_part",
            "concat",
            "concat_ws",
            ("length", ("char_length", "character_length")),
            ("starts_with", ("startswith",)),
            ("ends_with", ("endswith",)),
            "contains",
            ("strpos", ("position", "instr")),
            "lpad",
            "rpad",
            "repeat",
            "reverse",
            "title",
            "initcap",
            ("squish", ("normalize_space",)),
            "translate",
            "ascii",
            "chr",
            ("levenshtein", ("edit_distance",)),
            "similarity",
            "soundex",
            ("regex_match", ("regexp_like", "rlike")),
            ("regex_extract", ("regexp_extract", "regexp_substr")),
            ("regex_replace", ("regexp_replace",)),
            "format",
        ],
        "temporal": [
            ("now", ("current_timestamp",)),
            ("today", ("current_date",)),
            "date_trunc",
            ("date_add", ("dateadd", "timestampadd")),
            ("date_diff", ("datediff",)),
            "year",
            "month",
            "day",
            "hour",
            "minute",
            "second",
            "weekday",
            "day_of_year",
            "week",
            "quarter",
            "date_part",
            "months_between",
            "parse_date",
            ("format_date", ("strftime",)),
            ("to_timestamp", ("to_datetime",)),
            ("epoch", ("unix_timestamp",)),
            "make_date",
            "last_day",
        ],
    },
)

__all__ = [
    "Param",
    "ScalarFunction",
    "describe_functions",
    "from_callable",
    "list_functions",
    "resolve",
    "scalar",
]


def list_functions(category: str | None = None) -> list[ScalarFunction]:
    """Registered functions (built-in and plugin), optionally filtered by category."""
    result = []
    for name in FUNCTIONS.names():
        function = resolve(name)
        if function is not None and (category is None or function.category == category):
            result.append(function)
    return result


def describe_functions(category: str | None = None) -> str:
    """One line per function: signature, determinism and the first docstring line."""
    lines = []
    for function in list_functions(category):
        aliases = FUNCTIONS.aliases_of(function.name) if function.name in FUNCTIONS else []
        alias_text = f" (aliases: {', '.join(aliases)})" if aliases else ""
        volatile = " [non-deterministic]" if not function.deterministic else ""
        lines.append(f"{function.signature()}{volatile}{alias_text}\n    {function.description}")
    return "\n".join(lines)
