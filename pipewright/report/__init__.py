"""Reports, tables and charts.

Build a :class:`Report` from blocks, then render it with :func:`render` or
write it with :func:`write_report`.  Importing this package declares the
``text``, ``markdown``, ``html`` and ``json`` renderers in
:data:`pipewright.core.registry.RENDERERS`; each renderer module is imported
when it is first used.
"""

from __future__ import annotations

from ..core.lazy import declare_components, lazy_exports
from ..core.registry import RENDERERS

declare_components(
    __name__,
    RENDERERS,
    {
        "render_html": [("html", ("htm",))],
        "render_json": ["json"],
        "render_markdown": [("markdown", ("md", "gfm"))],
        "render_text": [("text", ("txt", "plain"))],
    },
)

_EXPORTS: dict[str, str] = {
    "available_formats": "writer",
    "bar_chart": "chartspec",
    "BulletList": "document",
    "Callout": "document",
    "Chart": "document",
    "chart_from_table": "chartspec",
    "ChartSpec": "chartspec",
    "CodeBlock": "document",
    "ColumnFormat": "colfmt",
    "Divider": "document",
    "format_compact": "numfmt",
    "format_currency": "numfmt",
    "format_duration": "timefmt",
    "format_number": "numfmt",
    "format_percent": "numfmt",
    "format_value": "colfmt",
    "get_renderer": "base",
    "Heading": "document",
    "histogram_chart": "chartspec",
    "HtmlRenderer": "render_html",
    "JsonRenderer": "render_json",
    "KeyValue": "document",
    "line_chart": "chartspec",
    "load_report": "render_json",
    "MarkdownRenderer": "render_markdown",
    "Paragraph": "document",
    "parse_format": "colfmt",
    "pie_chart": "chartspec",
    "render": "writer",
    "render_ascii": "ascii_charts",
    "render_svg": "svg_charts",
    "Renderer": "base",
    "Report": "document",
    "run_summary": "summaries",
    "scatter_chart": "chartspec",
    "Section": "document",
    "Series": "chartspec",
    "sparkline": "ascii_charts",
    "sparkline_chart": "chartspec",
    "table_diff": "diff",
    "table_stats": "stats",
    "table_summary": "summaries",
    "table_to_text": "render_text",
    "TableBlock": "document",
    "TableDiff": "diff",
    "TextRenderer": "render_text",
    "validation_summary": "summaries",
    "write_report": "writer",
}

__getattr__, __dir__ = lazy_exports(__name__, _EXPORTS)

__all__ = [
    "BulletList",
    "Callout",
    "Chart",
    "ChartSpec",
    "CodeBlock",
    "ColumnFormat",
    "Divider",
    "Heading",
    "HtmlRenderer",
    "JsonRenderer",
    "KeyValue",
    "MarkdownRenderer",
    "Paragraph",
    "Renderer",
    "Report",
    "Section",
    "Series",
    "TableBlock",
    "TableDiff",
    "TextRenderer",
    "available_formats",
    "bar_chart",
    "chart_from_table",
    "format_compact",
    "format_currency",
    "format_duration",
    "format_number",
    "format_percent",
    "format_value",
    "get_renderer",
    "histogram_chart",
    "line_chart",
    "load_report",
    "parse_format",
    "pie_chart",
    "render",
    "render_ascii",
    "render_svg",
    "run_summary",
    "scatter_chart",
    "sparkline",
    "sparkline_chart",
    "table_diff",
    "table_stats",
    "table_summary",
    "table_to_text",
    "validation_summary",
    "write_report",
]
