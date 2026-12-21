import pytest

from workflow_hub.engine import execute, parse_workflow
from workflow_hub.expr import ExprError, evaluate


def test_large_integer_condition_routes_to_correct_branch():
    spec = """name: exact-id
version: 1
nodes:
  - {id: start, type: start}
  - id: gate
    type: condition
    config: {expression: "ticket == 9007199254740993"}
  - {id: yes_end, type: end}
  - {id: no_end, type: end}
edges:
  - {from: start, to: gate}
  - {from: gate, to: yes_end, when: "true"}
  - {from: gate, to: no_end, when: "false"}
"""
    graph = parse_workflow(spec)
    for value, expected in [(9007199254740993, "yes_end"), (9007199254740992, "no_end")]:
        assert execute(graph, {"ticket": value})["states"][expected] == "succeeded"


def test_negative_integers_and_decimals_remain_supported():
    assert evaluate("-9007199254740993 < -9007199254740992", {})
    assert evaluate("12.5 >= 12.25", {})


def test_malformed_decimal_uses_expression_error():
    with pytest.raises(ExprError):
        evaluate("1.2.3", {})
