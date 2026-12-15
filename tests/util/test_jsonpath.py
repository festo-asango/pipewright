import pytest

from pipewright.util.jsonpath import get, get_all

STORE = {
    "store": {
        "book": [
            {"author": "Rees", "title": "Sayings", "price": 8.95},
            {"author": "Waugh", "title": "Sword", "price": 12.99},
            {"author": "Melville", "title": "Moby Dick", "isbn": "0-553", "price": 8.99},
        ],
        "bicycle": {"color": "red", "price": 19.95},
    },
}


@pytest.mark.parametrize(
    ("path", "expected"),
    [("$.store.bicycle.color", "red"), ("$.store.book[-1].title", "Moby Dick"), ("$.store.book[0].author", "Rees")],
)
def test_singular_paths(path, expected):
    assert get(STORE, path) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("$.store.book[*].price", [8.95, 12.99, 8.99]),
        ("$..book[?(@.price < 10)].title", ["Sayings", "Moby Dick"]),
    ],
)
def test_multi_value_paths(path, expected):
    assert get_all(STORE, path) == expected
