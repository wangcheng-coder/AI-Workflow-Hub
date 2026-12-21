import pytest

from workflow_hub.engine import WorkflowError, parse_workflow


@pytest.mark.parametrize("bad_type", ["[pass]", "{kind: pass}"])
def test_structured_node_types_return_validation_error(bad_type):
    text = ("name: demo\nversion: 1\nnodes:\n  - {id: start, type: start}\n"
            "  - id: operation\n    type: " + bad_type + "\n  - {id: end, type: end}")
    with pytest.raises(WorkflowError):
        parse_workflow(text)
