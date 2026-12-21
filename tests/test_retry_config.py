import pytest

from workflow_hub.engine import WorkflowError, parse_workflow


def workflow(config):
    return "name: retries\nversion: 1\nnodes:\n  - {id: start, type: start, config: " + config + "}\n  - {id: end, type: end}\nedges: [{from: start, to: end}]"


@pytest.mark.parametrize("config", ["[wrong]", "{retry: [1]}", "{retry: {max: many}}", "{retry: {max: 1.5}}", "{retry: {max: true}}"])
def test_bad_retry_config_is_a_validation_error(config):
    with pytest.raises(WorkflowError):
        parse_workflow(workflow(config))


def test_digit_string_retry_count_remains_supported():
    assert parse_workflow(workflow("{retry: {max: '2'}}"))["name"] == "retries"