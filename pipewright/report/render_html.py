"""Self-contained HTML renderer.

The output is a single page with inline CSS (light and dark themes chosen
by ``prefers-color-scheme``), inline SVG charts, an optional table of
contents and a small inline script that makes tables sortable by clicking
(or pressing Enter on) a column header.  Every piece of text is escaped;
links with unsafe schemes are rendered as plain text.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import html
from typing import Any

from ..core.errors import ConfigError
from ..core.registry import RENDERERS
from ..core.types import DataType, is_null
from .base import Renderer
from .chartspec import ChartSpec
from .colfmt import format_value, header_labels
from .document import (
    BulletList,
    Callout,
    Chart,
    CodeBlock,
    Divider,
    Heading,
    KeyValue,
    OutlineEntry,
    Paragraph,
    Report,
    Section,
    TableBlock,
    section_level,
)
from .inline import parse_inline, render_spans, safe_href
from .numfmt import format_integer
from .svg_charts import render_svg
from .textutil import Alignment

_ICONS = {"info": "ℹ", "warning": "⚠", "error": "✖", "success": "✔"}

PAGE_CSS = """
:root{color-scheme:light dark;--bg:#f9f9f9;--surface:#ffffff;--ink:#191919;--muted:#666666;--line:#e7e7e7;
--accent:#1b64be;--code:#f1f1f1;--row:#fafafa;--info:#257de0;--warning:#fbb315;--error:#dc3c3d;--success:#0aac23}
@media (prefers-color-scheme: dark){:root{--bg:#0b0b0b;--surface:#191919;--ink:#efefef;--muted:#9c9c9c;
--line:#303030;--accent:#6aabf1;--code:#222222;--row:#1e1e1e;--info:#338ced}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1080px;margin:0 auto;padding:32px 24px 64px}
h1,h2,h3,h4,h5,h6{line-height:1.25;margin:1.6em 0 .6em}
h1{font-size:2em;margin-top:0}
.pw-subtitle{color:var(--muted);font-size:1.1em;margin-top:-.4em}
a{color:var(--accent)}
.pw-anchor{opacity:0;margin-left:.4em;text-decoration:none;font-weight:400}
h2:hover .pw-anchor,h3:hover .pw-anchor,h4:hover .pw-anchor{opacity:.6}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.9em}
code{background:var(--code);padding:.1em .35em;border-radius:4px}
pre{background:var(--code);padding:12px 16px;border-radius:6px;overflow:auto}
pre code{background:none;padding:0}
.pw-meta{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px;margin:16px 0;color:var(--muted)}
.pw-meta dt{font-weight:600}
.pw-meta dd{margin:0;color:var(--ink)}
.pw-toc{background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:12px 20px;margin:24px 0}
.pw-toc ul{margin:.2em 0;padding-left:1.2em}
.pw-toc strong{display:block;margin-bottom:.3em}
.pw-table-wrap{overflow:auto;margin:12px 0;border:1px solid var(--line);border-radius:8px;background:var(--surface)}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:6px 12px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{position:sticky;top:0;background:var(--surface);font-weight:600;white-space:nowrap}
tbody tr:nth-child(even){background:var(--row)}
tbody tr:last-child td{border-bottom:0}
.pw-right{text-align:right}.pw-center{text-align:center}
.pw-null{color:var(--muted)}
.pw-sortable th{cursor:pointer;user-select:none}
.pw-sortable th[aria-sort=ascending]::after{content:" \\25B2";font-size:.7em}
.pw-sortable th[aria-sort=descending]::after{content:" \\25BC";font-size:.7em}
.pw-caption,.pw-note{color:var(--muted);font-size:.9em;margin:4px 0 16px}
.pw-callout{border-left:4px solid var(--info);background:var(--surface);padding:10px 16px;border-radius:0 6px 6px 0;margin:16px 0}
.pw-callout p{margin:.2em 0}
.pw-callout-title,.pw-block-title{font-weight:600;margin:16px 0 6px}
.pw-warning{border-left-color:var(--warning)}.pw-error{border-left-color:var(--error)}.pw-success{border-left-color:var(--success)}
figure{margin:16px 0;background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:12px;overflow:auto}
figure svg{max-width:100%;height:auto}
figcaption{color:var(--muted);font-size:.9em;margin-top:6px}
details{margin-top:8px}
hr{border:0;border-top:1px solid var(--line);margin:32px 0}
"""

SORT_SCRIPT = """
(function(){
  function key(cell){var v=cell.getAttribute("data-sort");return v===null?cell.textContent.trim():v;}
  document.querySelectorAll("table.pw-sortable").forEach(function(table){
    var headers=table.tHead?table.tHead.rows[0].cells:[];
    Array.prototype.forEach.call(headers,function(th,index){
      th.tabIndex=0;
      function sort(){
        var body=table.tBodies[0];if(!body)return;
        var rows=Array.prototype.slice.call(body.rows);
        var ascending=th.getAttribute("aria-sort")!=="ascending";
        var numeric=th.getAttribute("data-type")==="number";
        rows.sort(function(a,b){
          var x=key(a.cells[index]),y=key(b.cells[index]);
          if(x===""||y===""){return x===y?0:(x===""?1:-1);}
          var r=numeric?parseFloat(x)-parseFloat(y):x.localeCompare(y,undefined,{numeric:true});
          return ascending?r:-r;
        });
        Array.prototype.forEach.call(headers,function(h){h.removeAttribute("aria-sort");});
        th.setAttribute("aria-sort",ascending?"ascending":"descending");
        rows.forEach(function(r){body.appendChild(r);});
      }
      th.addEventListener("click",sort);
      th.addEventListener("keydown",function(e){if(e.key==="Enter"||e.key===" "){e.preventDefault();sort();}});
    });
  });
})();
"""


def esc(text: Any) -> str:
    """Escape text for element content and attribute values."""
    return html.escape(str(text), quote=True)


def inline_to_html(text: str) -> str:
    """Inline markup as HTML (``<strong>``, ``<em>``, ``<code>``, ``<a>``)."""

    def link(label: str, href: str) -> str:
        target = safe_href(href)
        if target is None:
            return label
        return f'<a href="{esc(target)}">{label}</a>'

    return render_spans(
        parse_inline(text),
        text=esc,
        code=lambda t: f"<code>{esc(t)}</code>",
        em=lambda t: f"<em>{t}</em>",
        strong=lambda t: f"<strong>{t}</strong>",
        link=link,
    )


def sort_key(value: Any) -> str | None:
    """Machine-sortable representation stored in ``data-sort`` (``None`` keeps the text)."""
    if is_null(value):
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float, decimal.Decimal)):
        return repr(float(value))
    if isinstance(value, (_dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return repr(value.total_seconds())
    return None


@RENDERERS.register("html", aliases=("htm",))
class HtmlRenderer(Renderer):
    """Single-file HTML page.

    Options: ``toc`` (``True``, ``False`` or ``None`` for automatic when the
    report has three or more sections/headings), ``sortable`` tables,
    ``charts`` (``svg`` or ``none``), ``chart_data`` (collapsible data table
    under each chart), ``fragment`` (only the ``<main>`` element, for
    embedding), ``lang`` and ``extra_css``.
    """

    name = "html"
    extensions = (".html", ".htm")
    media_type = "text/html"

    def __init__(
        self,
        toc: bool | None = None,
        sortable: bool = True,
        charts: str = "svg",
        chart_data: bool = True,
        fragment: bool = False,
        lang: str = "en",
        extra_css: str = "",
    ) -> None:
        super().__init__()
        if charts not in ("svg", "none"):
            raise ConfigError(f"unknown chart mode {charts!r}; expected 'svg' or 'none'")
        self.toc = toc
        self.sortable = sortable
        self.charts = charts
        self.chart_data = chart_data
        self.fragment = fragment
        self.lang = lang
        self.extra_css = extra_css
        self._chart_count = 0

    def render(self, report: Report) -> str:
        self._chart_count = 0
        body = super().render(report)
        main = f'<main class="pw-report">\n{body}</main>\n'
        if self.fragment:
            return main
        has_tables = bool(report.find(TableBlock))
        script = f"<script>{SORT_SCRIPT}</script>\n" if self.sortable and has_tables else ""
        css = PAGE_CSS + (self.extra_css or "")
        return (
            f'<!DOCTYPE html>\n<html lang="{esc(self.lang)}">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f"<title>{esc(report.title)}</title>\n<style>{css}</style>\n</head>\n<body>\n{main}{script}</body>\n</html>\n"
        )

    def join(self, parts: list[str], *, top_level: bool) -> str:
        return "\n".join(parts) + ("\n" if top_level else "")

    def render_title(self, report: Report) -> str:
        parts = [f"<h1>{inline_to_html(report.title)}</h1>"]
        if report.subtitle:
            parts.append(f'<p class="pw-subtitle">{inline_to_html(report.subtitle)}</p>')
        if report.metadata:
            items = "".join(f"<dt>{esc(k)}</dt><dd>{esc(format_value(v))}</dd>" for k, v in report.metadata.items())
            parts.append(f'<dl class="pw-meta">{items}</dl>')
        entries = report.outline()
        if self.toc or (self.toc is None and len(entries) >= 3):
            parts.append(self.table_of_contents(entries))
        return "\n".join(parts)

    def table_of_contents(self, entries: list[OutlineEntry]) -> str:
        """Nested ``<ul>`` of links to every section and heading."""
        if not entries:
            return ""
        base = min(e.level for e in entries)
        out = ['<nav class="pw-toc" aria-label="Contents"><strong>Contents</strong>']
        depth = 0
        for entry in entries:
            level = entry.level - base + 1
            while depth < level:
                out.append("<ul>")
                depth += 1
            while depth > level:
                out.append("</ul>")
                depth -= 1
            out.append(f'<li><a href="#{esc(entry.anchor)}">{inline_to_html(entry.title)}</a></li>')
        out.append("</ul>" * depth + "</nav>")
        return "".join(out)

    def _heading(self, text: str, level: int, anchor: str) -> str:
        link = f'<a class="pw-anchor" href="#{esc(anchor)}" aria-hidden="true">#</a>' if anchor else ""
        ident = f' id="{esc(anchor)}"' if anchor else ""
        return f"<h{level}{ident}>{inline_to_html(text)}{link}</h{level}>"

    def section_heading(self, section: Section, depth: int) -> str:
        return self._heading(section.title, section_level(depth), self.anchor(section))

    def render_section(self, block: Section, depth: int) -> str:
        inner = super().render_section(block, depth)
        return f'<section class="pw-section">\n{inner}\n</section>'

    def render_heading(self, block: Heading, depth: int) -> str:
        return self._heading(block.text, block.level, self.anchor(block))

    def render_paragraph(self, block: Paragraph, depth: int) -> str:
        return f"<p>{inline_to_html(block.text)}</p>"

    def render_list(self, block: BulletList, depth: int) -> str:
        tag = "ol" if block.ordered else "ul"
        items = "".join(f"<li>{inline_to_html(item)}</li>" for item in block.items)
        return f"<{tag}>{items}</{tag}>"

    def render_table(self, block: TableBlock, depth: int) -> str:
        visible = block.visible_table()
        formats = block.column_formats()
        columns = visible.columns
        out = []
        if block.title:
            out.append(f'<p class="pw-block-title">{inline_to_html(block.title)}</p>')
        if not columns:
            out.append('<p class="pw-note">(no columns)</p>')
            return "\n".join(out)
        classes = {Alignment.RIGHT: ' class="pw-right"', Alignment.CENTER: ' class="pw-center"'}
        aligns = [classes.get(formats[c].align or Alignment.LEFT, "") for c in columns]
        head = []
        for name, label, align in zip(columns, header_labels(columns, formats), aligns):
            dtype = visible.schema.dtype_of(name)
            kind = "number" if dtype.is_numeric or dtype in (DataType.BOOL, DataType.DURATION) else "text"
            head.append(f'<th scope="col" data-type="{kind}"{align}>{esc(label)}</th>')
        rows = []
        for row in visible.rows:
            cells = []
            for name, align in zip(columns, aligns):
                value = row[name]
                text = formats[name].format(value)
                key = sort_key(value)
                sort_attr = f' data-sort="{esc(key)}"' if key is not None else ""
                if is_null(value):
                    cells.append(f'<td{align}{sort_attr}><span class="pw-null">{esc(text)}</span></td>')
                else:
                    cells.append(f"<td{align}{sort_attr}>{esc(text)}</td>")
            rows.append("<tr>" + "".join(cells) + "</tr>")
        table_class = ' class="pw-sortable"' if self.sortable else ""
        caption = f"<caption hidden>{esc(block.title)}</caption>" if block.title else ""
        out.append(
            f'<div class="pw-table-wrap"><table{table_class}>{caption}<thead><tr>{"".join(head)}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>'
        )
        notes = []
        if not visible.num_rows:
            notes.append("(no rows)")
        if block.hidden_rows:
            plural = "s" if block.hidden_rows != 1 else ""
            notes.append(
                f"… {format_integer(block.hidden_rows)} more row{plural} "
                f"(showing {format_integer(visible.num_rows)} of {format_integer(block.table.num_rows)})"
            )
        if notes:
            out.append(f'<p class="pw-note">{esc(" ".join(notes))}</p>')
        if block.caption:
            out.append(f'<p class="pw-caption">{inline_to_html(block.caption)}</p>')
        return "\n".join(out)

    def render_key_value(self, block: KeyValue, depth: int) -> str:
        items = "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in block.formatted())
        title = f'<p class="pw-block-title">{inline_to_html(block.title)}</p>' if block.title else ""
        return f'{title}<dl class="pw-meta">{items}</dl>'

    def render_chart(self, block: Chart, depth: int) -> str:
        if self.charts == "none":
            return ""
        self._chart_count += 1
        svg = render_svg(block.spec, id_prefix=f"pw-chart-{self._chart_count}")
        parts = [f'<figure class="pw-figure">{svg}']
        if block.caption:
            parts.append(f"<figcaption>{inline_to_html(block.caption)}</figcaption>")
        if self.chart_data:
            parts.append(self._chart_data(block.spec))
        parts.append("</figure>")
        return "".join(parts)

    def _chart_data(self, spec: ChartSpec) -> str:
        """Collapsible table with the numbers behind a chart (the accessible view)."""
        if spec.categories:
            head = [spec.x_label or "category"] + [s.name for s in spec.series]
            body = [[c] + [format_value(s.values[i]) for s in spec.series] for i, c in enumerate(spec.categories)]
        else:
            head = ["series", "x", "y"]
            body = [[s.name, format_value(x), format_value(y)] for s in spec.series for x, y in s.points()]
        thead = "".join(f'<th scope="col">{esc(h)}</th>' for h in head)
        tbody = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in row) + "</tr>" for row in body[:500])
        return f"<details><summary>Data</summary><table><thead><tr>{thead}</tr></thead><tbody>{tbody}</tbody></table></details>"

    def render_code(self, block: CodeBlock, depth: int) -> str:
        language = f' class="language-{esc(block.language)}"' if block.language else ""
        title = f'<p class="pw-block-title">{inline_to_html(block.title)}</p>' if block.title else ""
        return f"{title}<pre><code{language}>{esc(block.code)}</code></pre>"

    def render_callout(self, block: Callout, depth: int) -> str:
        role = ' role="alert"' if block.level == "error" else ' role="note"'
        title = f'<p class="pw-callout-title">{_ICONS[block.level]} {inline_to_html(block.label)}</p>'
        return f'<div class="pw-callout pw-{block.level}"{role}>{title}<p>{inline_to_html(block.text)}</p></div>'

    def render_divider(self, block: Divider, depth: int) -> str:
        return "<hr>"
