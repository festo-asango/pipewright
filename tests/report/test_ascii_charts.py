from pipewright.report.ascii_charts import hbar, sparkline


def test_hbar_scales_bars_to_width():
    chart = hbar(["a", "bb"], [1, 2], width=20, unicode=False)
    # 20 cells minus label (2), value (1) and separators (3) leaves 14 for the longest bar
    assert chart.splitlines() == ["a  |####### 1", "bb |############## 2"]


def test_sparkline_levels_and_gaps():
    assert sparkline([0, 7]) == "▁█"
    assert sparkline([1, None, 1]) == "▅ ▅"
    assert sparkline([0, 1, 2, 3, 4, 5, 6], unicode=False) == "_.-~=*#"
    assert sparkline([None, None]) == "  "
    assert sparkline([5, 10], low=0, high=10) == "▅█"
