import pytest

from workflow_hub.engine import WorkflowError, parse_workflow


FLOW = "name: orders\nversion: 1\nnodes:\n  - {id: s, type: start}\n  - {id: e, type: end}\n"


@pytest.mark.parametrize("value", ["{}", "false", "0", "''"])
def test_empty_non_lists_are_invalid_input_declarations(value):
    with pytest.raises(WorkflowError, match="inputs"):
        parse_workflow(FLOW + "inputs: " + value)


@pytest.mark.parametrize("line", ["", "inputs: null", "inputs: []"])
def test_no_input_declarations_remain_optional(line):
    assert parse_workflow(FLOW + line)["name"] == "orders"
