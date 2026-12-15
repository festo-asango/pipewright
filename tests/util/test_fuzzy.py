import pytest

from pipewright.util.fuzzy import best_match
from pipewright.util.similarity import levenshtein


@pytest.mark.parametrize(
    ("a", "b", "distance"),
    [("kitten", "sitting", 3), ("", "abc", 3), ("flaw", "lawn", 2), ("same", "same", 0)],
)
def test_levenshtein(a, b, distance):
    assert levenshtein(a, b) == distance
    assert levenshtein(b, a) == distance


def test_best_match_normalises_and_applies_cutoff():
    choices = ["Apple Inc.", "Maple Syrup", "Grape"]
    match = best_match("apple inc", choices)
    assert (match.choice, match.key, match.score) == ("Apple Inc.", 0, 1.0)
    assert best_match("zzz", choices, cutoff=0.8) is None
