import pytest

from workflow_hub.engine import WorkflowError, execute, parse_workflow


FLOW = ("name: demo\nversion: 1\nnodes:\n  - {id: s, type: start}\n  - {id: e, type: end}\n"
        "edges: [{from: s, to: e}]\ninputs:\n  - {name: label, required: %s}")


@pytest.mark.parametrize("value", ["'false'", "1", "null"])
def test_non_boolean_required_flag_is_rejected_at_parse_time(value):
    with pytest.raises(WorkflowError, match="required"):
        parse_workflow(FLOW % value)


def test_boolean_required_flag_remains_effective():
    execute(parse_workflow(FLOW % "false"))
    with pytest.raises(WorkflowError):
        execute(parse_workflow(FLOW % "true"))