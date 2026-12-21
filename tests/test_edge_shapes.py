import pytest

from workflow_hub.engine import WorkflowError, parse_workflow


@pytest.mark.parametrize("edges", ["{from: start, to: end}", "{}", "bad", "[null]", "[bad]", "[{from: [start], to: end}]"], ids=["mapping", "empty-object", "scalar", "null-edge", "scalar-edge", "list-id"])
def test_invalid_edge_shape_raises_domain_error(edges):
    text = "name: demo\nversion: 1\nnodes: [{id: start, type: start}, {id: end, type: end}]\nedges: " + edges
    with pytest.raises(WorkflowError):
        parse_workflow(text)


def test_valid_edges_are_preserved():
    data = parse_workflow("name: demo\nversion: 1\nnodes: [{id: start, type: start}, {id: end, type: end}]\nedges: [{from: start, to: end}]")
    assert data["edges"] == [{"from": "start", "to": "end"}]
