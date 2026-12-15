import pytest

from pipewright.core.errors import CycleError, PipelineError
from pipewright.pipeline.dag import DAG


@pytest.fixture
def diamond():
    # a -> b -> d, a -> c -> d, e independent
    return DAG.from_dependencies({"a": [], "b": ["a"], "c": ["a"], "d": ["b", "c"], "e": []})


def test_structure_queries(diamond):
    assert diamond.roots() == ["a", "e"]
    assert diamond.leaves() == ["d", "e"]
    assert diamond.upstream("d") == ["b", "c"]
    assert diamond.ancestors("d") == {"a", "b", "c"}
    assert diamond.descendants("a") == {"b", "c", "d"}


def test_topological_order_and_levels(diamond):
    assert diamond.topological_order() == ["a", "b", "c", "d", "e"]
    assert diamond.levels() == [["a", "e"], ["b", "c"], ["d"]]
    reordered = DAG.from_dependencies({"d": ["b", "c"], "c": ["a"], "b": ["a"], "a": []})
    assert reordered.topological_order() == ["a", "c", "b", "d"]


def test_cycle_detection_reports_path():
    dag = DAG.from_dependencies({"a": ["c"], "b": ["a"], "c": ["b"], "x": []})
    with pytest.raises(CycleError) as info:
        dag.topological_order()
    assert info.value.cycle == ["a", "b", "c", "a"]


def test_unknown_dependency_suggests_name():
    with pytest.raises(PipelineError, match="depends on unknown step 'clen'; did you mean 'clean'"):
        DAG.from_dependencies({"clean": [], "load": ["clen"]})


def test_subgraph_keeps_inner_edges(diamond):
    assert diamond.subgraph(["a", "b", "d"]).edges == [("a", "b"), ("b", "d")]
