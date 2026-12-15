from pipewright.util.template import Template, render


def test_variables_are_escaped_unless_raw():
    context = {"title": "<b>Q&A</b>", "user": {"name": "ana"}}
    assert render("{{ title }} {{ user.name }}", context) == "&lt;b&gt;Q&amp;A&lt;/b&gt; ana"
    assert render("{{{ title }}}", context) == "<b>Q&A</b>"


def test_sections_loop_over_lists():
    template = Template("{{# items }}{{ name }};{{/ items }}")
    assert template.render(items=[{"name": "a"}, {"name": "b"}]) == "a;b;"
    assert template.render(items=[]) == ""


def test_filters_chain():
    assert render("{{ name | upper }}", name="ana") == "ANA"
