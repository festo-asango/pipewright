import pytest

from pipewright.util.text import camel_case, constant_case, kebab_case, pascal_case, slugify, snake_case, split_words


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("parseHTTPResponse2", ["parse", "HTTP", "Response", "2"]),
        ("user_id-value", ["user", "id", "value"]),
        ("  Crème brûlée ", ["Crème", "brûlée"]),
    ],
)
def test_split_words(text, words):
    assert split_words(text) == words


def test_case_styles_round_trip():
    source = "XMLHttpRequest handler"
    assert snake_case(source) == "xml_http_request_handler"
    assert kebab_case(source) == "xml-http-request-handler"
    assert constant_case(source) == "XML_HTTP_REQUEST_HANDLER"
    assert pascal_case(source) == "XmlHttpRequestHandler"
    assert camel_case(source) == "xmlHttpRequestHandler"
    assert snake_case(camel_case("order line item")) == "order_line_item"


@pytest.mark.parametrize(
    ("text", "options", "expected"),
    [
        ("Hello, Wörld! 2024 edition", {}, "hello-world-2024-edition"),
        ("Rock 'n' Roll", {"separator": "_"}, "rock_n_roll"),
    ],
)
def test_slugify(text, options, expected):
    assert slugify(text, **options) == expected
