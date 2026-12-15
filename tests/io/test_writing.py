import pytest

from pipewright.io.compression import compression_from_path, open_binary_reader, resolve_compression
from pipewright.io.encoding import open_text_reader
from pipewright.io.writing import atomic_file, open_text_output


def _write(path, text, **options):
    with open_text_output(path, **options) as handle:
        handle.write(text)


def _read(path, encoding="utf-8", member=None):
    text = open_text_reader(open_binary_reader(path, resolve_compression(path), member=member), encoding)
    try:
        return text.read()
    finally:
        text.close()


@pytest.mark.parametrize("suffix", [".gz", ""])
def test_text_round_trip_through_every_codec(tmp_path, suffix):
    target = tmp_path / f"data.txt{suffix}"
    _write(target, "héllo\nwörld\n")
    assert _read(target) == "héllo\nwörld\n"
    _write(target.with_name("sniffed"), "x", compression=compression_from_path(target))
    assert resolve_compression(target.with_name("sniffed")) == compression_from_path(target)


def test_atomic_file_keeps_original_on_failure(tmp_path):
    target = tmp_path / "data.txt"
    target.write_text("original")
    with pytest.raises(RuntimeError):
        with atomic_file(target) as handle:
            handle.write(b"partial")
            raise RuntimeError("boom")
    assert target.read_text() == "original"
    assert [p.name for p in tmp_path.iterdir()] == ["data.txt"]
