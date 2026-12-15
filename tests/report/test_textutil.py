from pipewright.report.textutil import Alignment, display_width, pad, truncate, wrap


def test_display_width_counts_cells():
    assert display_width("hello") == 5
    assert display_width("日本語") == 6
    assert display_width("e\u0301") == 1  # combining accent
    assert display_width("\x1b[31mred\x1b[0m") == 3


def test_truncate_keeps_display_width():
    assert truncate("hello world", 8) == "hello w…"
    assert truncate("short", 8) == "short"


def test_pad_alignments():
    assert pad("ab", 5) == "ab   "
    assert pad("ab", 5, "right") == "   ab"
    assert pad("ab", 6, Alignment.CENTER) == "  ab  "
    assert pad("日本", 6, "center") == " 日本 "
    assert pad("toolong", 3) == "toolong"


def test_wrap_words_and_long_words():
    assert wrap("The quick brown fox jumps over the lazy dog", 10) == ["The quick", "brown fox", "jumps over", "the lazy", "dog"]
    assert wrap("abcdefghijkl xy", 5) == ["abcde", "fghij", "kl xy"]
    assert wrap("abcdefghijkl", 5, break_long_words=False) == ["abcdefghijkl"]
    assert wrap("one\n\ntwo", 10) == ["one", "", "two"]
