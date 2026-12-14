import pytest

from workflow_hub.engine import NodeFailed, WorkflowError, dry_run, execute, parse_workflow
from workflow_hub.i18n import localize_error

LINEAR = """
name: linear
version: 1
nodes:
  - id: start
    type: start
  - id: mark
    type: script
    config: {action: set, key: message, value: hello}
  - id: end
    type: end
edges:
  - {from: start, to: mark}
  - {from: mark, to: end}
"""

BRANCH = """
name: branch
version: 1
nodes:
  - id: start
    type: start
  - id: gate
    type: condition
    config: {expression: "status == 'ok'"}
  - id: ok_end
    type: end
  - id: bad_end
    type: end
edges:
  - {from: start, to: gate}
  - {from: gate, to: ok_end, when: "true"}
  - {from: gate, to: bad_end, when: "false"}
"""


def test_parse_run_and_branch():
    result = execute(parse_workflow(LINEAR), {})
    assert result["status"] == "succeeded"
    assert result["context"]["message"] == "hello"
    yes = execute(parse_workflow(BRANCH), {"status": "ok"})
    assert yes["states"]["ok_end"] == "succeeded"
    assert yes["states"]["bad_end"] == "skipped"
    no = execute(parse_workflow(BRANCH), {"status": "bad"})
    assert no["states"]["bad_end"] == "succeeded"
    assert no["states"]["ok_end"] == "skipped"


def test_cycle_private_network_shell_and_timeout():
    with pytest.raises(WorkflowError, match="循环"):
        parse_workflow("""
        name: loop
        version: 1
        nodes:
          - {id: start, type: start}
          - {id: end, type: end}
        edges:
          - {from: start, to: end}
          - {from: end, to: start}
        """)
    blocked = execute(parse_workflow("""
        name: private
        version: 1
        nodes:
          - {id: start, type: start}
          - id: call
            type: http
            config: {url: "http://127.0.0.1/admin"}
          - {id: end, type: end}
        edges:
          - {from: start, to: call}
          - {from: call, to: end}
        """), resolver=lambda host: ["127.0.0.1"])
    assert blocked["status"] == "failed"
    assert blocked["shell_executed"] is False
    shell = execute(parse_workflow("""
        name: shell
        version: 1
        nodes:
          - {id: start, type: start}
          - id: danger
            type: shell
            config: {command: "rm -rf /"}
          - {id: end, type: end}
        edges:
          - {from: start, to: danger}
          - {from: danger, to: end}
        """))
    assert shell["states"]["danger"] == "succeeded"
    assert shell["logs"][1]["output"]["executed"] is False
    timed = execute(parse_workflow("""
        name: slow
        version: 1
        nodes:
          - {id: start, type: start}
          - id: wait
            type: delay
            config: {seconds: 10, timeout_seconds: 1}
          - {id: end, type: end}
        edges:
          - {from: start, to: wait}
          - {from: wait, to: end}
        """))
    assert timed["status"] == "failed"
    assert "超时" in timed["error"]


def test_retry_then_success_and_approval_resume():
    calls = {"n": 0}

    def transport(method, url, timeout):
        calls["n"] += 1
        if calls["n"] < 3:
            raise NodeFailed("temporary")
        return {"status": "ok"}

    workflow = parse_workflow("""
    name: retry
    version: 1
    nodes:
      - {id: start, type: start}
      - id: call
        type: http
        config:
          url: https://example.com/health
          retry: {max: 2}
      - {id: end, type: end}
    edges:
      - {from: start, to: call}
      - {from: call, to: end}
    """)
    result = execute(workflow, transport=transport, resolver=lambda host: ["93.184.216.34"])
    assert result["status"] == "succeeded"
    assert calls["n"] == 3

    approval = parse_workflow(open("examples/approval.yaml", encoding="utf-8").read())
    paused = execute(approval)
    assert paused["status"] == "paused"
    prior = {item["node"]: item["output"] for item in paused["logs"] if item["status"] == "succeeded"}
    resumed = execute(approval, approvals={"review": True}, prior=prior)
    assert resumed["status"] == "succeeded"
    assert resumed["states"]["start"] == "succeeded"


def test_boolean_when_and_mixed_comparison():
    workflow = parse_workflow("""
    name: flag
    version: 1
    nodes:
      - {id: start, type: start}
      - id: gate
        type: condition
        config: {expression: "count > 1"}
      - {id: end, type: end}
    edges:
      - {from: start, to: gate}
      - from: gate
        to: end
        when: true
    """)
    assert execute(workflow, {"count": 2})["status"] == "succeeded"
    failed = execute(workflow, {"count": "5"})
    assert failed["status"] == "failed"
    assert "类型" in failed["error"]


def test_resume_restores_script_and_http_context():
    calls = {"n": 0}

    def transport(method, url, timeout):
        calls["n"] += 1
        return {"count": 5}

    workflow = parse_workflow("""
    name: resume-context
    version: 1
    nodes:
      - {id: start, type: start}
      - id: remember
        type: script
        config: {action: set, key: label, value: kept}
      - id: call
        type: http
        config: {url: https://example.com/health}
      - {id: review, type: approval}
      - id: gate
        type: condition
        config: {expression: "count > 1"}
      - {id: end, type: end}
    edges:
      - {from: start, to: remember}
      - {from: remember, to: call}
      - {from: call, to: review}
      - {from: review, to: gate}
      - {from: gate, to: end, when: "true"}
    """)
    paused = execute(workflow, transport=transport, resolver=lambda host: ["93.184.216.34"])
    assert paused["status"] == "paused"
    assert calls["n"] == 1
    prior = {item["node"]: item["output"] for item in paused["logs"] if item["status"] == "succeeded"}
    resumed = execute(
        workflow,
        transport=transport,
        resolver=lambda host: ["93.184.216.34"],
        approvals={"review": True},
        prior=prior,
    )
    assert resumed["status"] == "succeeded"
    assert resumed["context"]["label"] == "kept"
    assert resumed["context"]["count"] == 5
    assert calls["n"] == 1


def test_http_url_uses_context_then_rejects_private_hosts():
    seen = {}

    def transport(method, url, timeout):
        seen["url"] = url
        return {}

    workflow = parse_workflow("""
    name: templated
    version: 1
    nodes:
      - {id: start, type: start}
      - id: call
        type: http
        config: {url: "https://{{host}}/health"}
      - {id: end, type: end}
    edges:
      - {from: start, to: call}
      - {from: call, to: end}
    """)
    done = execute(workflow, {"host": "example.com"}, transport=transport, resolver=lambda host: ["93.184.216.34"])
    assert done["status"] == "succeeded"
    assert seen["url"] == "https://example.com/health"
    blocked = execute(workflow, {"host": "127.0.0.1"}, transport=transport, resolver=lambda host: ["127.0.0.1"])
    assert blocked["status"] == "failed"


def test_script_can_copy_an_existing_variable():
    workflow = parse_workflow("""
    name: copy-var
    version: 1
    nodes:
      - {id: start, type: start}
      - id: copy
        type: script
        config: {action: set, key: alias, from: host}
      - {id: end, type: end}
    edges:
      - {from: start, to: copy}
      - {from: copy, to: end}
    """)
    done = execute(workflow, {"host": "example.com"})
    assert done["status"] == "succeeded"
    assert done["context"]["alias"] == "example.com"
    missing = execute(workflow, {})
    assert missing["status"] == "failed"


SWITCH = """
name: route
version: 1
nodes:
  - {id: start, type: start}
  - id: route
    type: switch
    config: {expression: channel}
  - id: mail
    type: script
    config: {action: set, key: via, value: email}
  - id: sms
    type: http
    config: {url: https://example.com/sms}
  - id: other
    type: script
    config: {action: set, key: via, value: other}
  - {id: end, type: end}
edges:
  - {from: start, to: route}
  - {from: route, to: mail, when: email}
  - {from: route, to: sms, when: sms}
  - {from: route, to: other}
  - {from: mail, to: end}
  - {from: sms, to: end}
  - {from: other, to: end}
"""


def test_switch_selects_one_branch_and_skips_the_rest():
    calls = {"n": 0}

    def transport(method, url, timeout):
        calls["n"] += 1
        return {}

    workflow = parse_workflow(SWITCH)
    email = execute(workflow, {"channel": "email"}, transport=transport, resolver=lambda host: ["93.184.216.34"])
    assert email["status"] == "succeeded"
    assert email["context"]["via"] == "email"
    assert email["states"]["sms"] == "skipped"
    assert email["states"]["other"] == "skipped"
    assert calls["n"] == 0
    route_log = next(item for item in email["logs"] if item["node"] == "route")
    assert route_log["output"]["matched"] == "email"
    assert route_log["output"]["branch"] == "email"

    other = execute(workflow, {"channel": "push"}, transport=transport, resolver=lambda host: ["93.184.216.34"])
    assert other["status"] == "succeeded"
    assert other["context"]["via"] == "other"
    assert other["states"]["mail"] == "skipped"
    assert other["states"]["sms"] == "skipped"
    assert calls["n"] == 0

    sms = execute(workflow, {"channel": "sms"}, transport=transport, resolver=lambda host: ["93.184.216.34"])
    assert sms["status"] == "succeeded"
    assert sms["states"]["mail"] == "skipped"
    assert sms["states"]["other"] == "skipped"
    assert calls["n"] == 1

    missing = execute(workflow, {})
    assert missing["status"] == "failed"
    assert "channel" in missing["error"]

    numbered = parse_workflow("""
    name: numbered
    version: 1
    nodes:
      - {id: start, type: start}
      - id: route
        type: switch
        config: {expression: count}
      - id: two
        type: script
        config: {action: set, key: picked, value: two}
      - {id: end, type: end}
    edges:
      - {from: start, to: route}
      - {from: route, to: two, when: 2}
      - {from: two, to: end}
    """)
    assert execute(numbered, {"count": 2})["context"]["picked"] == "two"
    missed = execute(numbered, {"count": 3})
    assert missed["status"] == "failed"
    assert missed["states"]["two"] == "skipped"

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert plan["network"] is False
    assert "switch" in [step["type"] for step in plan["steps"]]

    with pytest.raises(WorkflowError, match="默认边"):
        parse_workflow("""
        name: two-defaults
        version: 1
        nodes:
          - {id: start, type: start}
          - id: route
            type: switch
            config: {expression: channel}
          - {id: a, type: end}
          - {id: b, type: end}
        edges:
          - {from: start, to: route}
          - {from: route, to: a}
          - {from: route, to: b}
        """)
    with pytest.raises(WorkflowError, match="不能重复"):
        parse_workflow(SWITCH.replace("when: sms", "when: email", 1))
    with pytest.raises(WorkflowError, match="布尔"):
        parse_workflow(SWITCH.replace("when: email", "when: true", 1))
    with pytest.raises(WorkflowError, match="expression"):
        parse_workflow(SWITCH.replace("expression: channel", "expression: ''"))


EACH = """
name: each
version: 1
nodes:
  - {id: start, type: start}
  - id: each
    type: foreach
    config:
      list: names
      item: name
      max: 3
      into: flags
      expression: "name == 'a'"
  - id: after
    type: script
    config: {action: set, key: once, value: done}
  - id: review
    type: approval
  - {id: end, type: end}
edges:
  - {from: start, to: each}
  - {from: each, to: after}
  - {from: after, to: review}
  - {from: review, to: end}
"""


def test_foreach_collects_each_item_until_max():
    workflow = parse_workflow(EACH)
    done = execute(workflow, {"names": ["a", "b", "a"]}, approvals={"review": True})
    assert done["status"] == "succeeded"
    assert done["context"]["flags"] == [True, False, True]
    assert done["context"]["name"] == "a"
    assert done["context"]["once"] == "done"
    assert sum(1 for item in done["logs"] if item["node"] == "after") == 1
    each_log = next(item for item in done["logs"] if item["node"] == "each")
    assert each_log["output"]["count"] == 3

    paused = execute(workflow, {"names": ["b"]})
    assert paused["status"] == "paused"
    assert paused["context"]["flags"] == [False]
    prior = {item["node"]: item["output"] for item in paused["logs"] if item["status"] == "succeeded"}
    resumed = execute(workflow, approvals={"review": True}, prior=prior)
    assert resumed["status"] == "succeeded"
    assert resumed["context"]["flags"] == [False]
    assert resumed["context"]["name"] == "b"

    empty = execute(workflow, {"names": []}, approvals={"review": True})
    assert empty["status"] == "succeeded"
    assert empty["context"]["flags"] == []
    assert "name" not in empty["context"]

    copied = parse_workflow("""
    name: copy-items
    version: 1
    nodes:
      - {id: start, type: start}
      - id: each
        type: foreach
        config: {list: names, item: name, max: 3, into: flags}
      - {id: end, type: end}
    edges:
      - {from: start, to: each}
      - {from: each, to: end}
    """)
    assert execute(copied, {"names": ["a", "b"]})["context"]["flags"] == ["a", "b"]

    too_long = execute(workflow, {"names": ["a", "b", "c", "d"]}, approvals={"review": True})
    assert too_long["status"] == "failed"
    assert "最大次数" in too_long["error"]
    assert "flags" not in too_long["context"]
    assert "name" not in too_long["context"]
    assert too_long["states"]["after"] == "pending" or too_long["states"]["after"] == "skipped"
    assert localize_error(too_long["error"], "en") == "A foreach node exceeded its max iterations"

    not_list = execute(workflow, {"names": "ab"}, approvals={"review": True})
    assert not_list["status"] == "failed"
    assert "列表" in not_list["error"]
    missing = execute(workflow, {}, approvals={"review": True})
    assert missing["status"] == "failed"
    assert "names" in missing["error"]

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert [step["type"] for step in plan["steps"]].count("foreach") == 1

    with pytest.raises(WorkflowError, match="1 到 20"):
        parse_workflow(EACH.replace("max: 3", "max: 21"))
    with pytest.raises(WorkflowError, match="同名"):
        parse_workflow(EACH.replace("item: name", "item: names"))
    with pytest.raises(WorkflowError, match="变量名"):
        parse_workflow(EACH.replace("list: names", "list: 1"))


CHECK = """
name: check
version: 1
nodes:
  - {id: start, type: start}
  - id: check
    type: assert
    config:
      expression: "count > 0"
      message: "count 必须大于 0"
      retry: {max: 2}
  - id: mark
    type: script
    config: {action: set, key: ok, value: kept}
  - {id: end, type: end}
edges:
  - {from: start, to: check}
  - {from: check, to: mark}
  - {from: mark, to: end}
"""


def test_assert_fails_the_run_without_retry():
    workflow = parse_workflow(CHECK)
    done = execute(workflow, {"count": 2, "items": ["a"]})
    assert done["status"] == "succeeded"
    assert done["context"]["ok"] == "kept"
    assert done["context"]["count"] == 2
    check_log = next(item for item in done["logs"] if item["node"] == "check")
    assert check_log["output"] == {"asserted": True}
    assert done["attempts"]["check"] == 1

    failed = execute(workflow, {"count": 0})
    assert failed["status"] == "failed"
    assert failed["error"] == "断言失败: count 必须大于 0"
    assert localize_error(failed["error"], "en") == "Assertion failed: count 必须大于 0"
    assert failed["states"]["check"] == "failed"
    assert failed["states"]["mark"] == "pending"
    assert "ok" not in failed["context"]
    assert failed["attempts"]["check"] == 0
    assert [item["status"] for item in failed["logs"] if item["node"] == "check"] == ["failed"]

    blank = parse_workflow(CHECK.replace('message: "count 必须大于 0"', "message: null").replace("count > 0", "items"))
    empty = execute(blank, {"items": []})
    assert empty["status"] == "failed"
    assert empty["error"] == "断言失败"
    assert localize_error(empty["error"], "en") == "Assertion failed"
    assert empty["attempts"]["check"] == 0

    missing = execute(workflow, {})
    assert missing["status"] == "failed"
    assert "count" in missing["error"]

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert "assert" in [step["type"] for step in plan["steps"]]

    with pytest.raises(WorkflowError, match="expression"):
        parse_workflow(CHECK.replace('expression: "count > 0"', 'expression: ""'))
    with pytest.raises(WorkflowError, match="message"):
        parse_workflow(CHECK.replace('message: "count 必须大于 0"', 'message: " "'))
    with pytest.raises(WorkflowError, match="不支持的表达式"):
        parse_workflow(CHECK.replace('expression: "count > 0"', 'expression: "??"'))


MAPPED = """
name: mapped
version: 1
nodes:
  - {id: start, type: start}
  - id: each
    type: map
    config:
      list: names
      item: name
      max: 3
      into: flags
      expression: "name == 'a'"
      retry: {max: 2}
  - id: after
    type: script
    config: {action: set, key: once, value: done}
  - id: review
    type: approval
  - {id: end, type: end}
edges:
  - {from: start, to: each}
  - {from: each, to: after}
  - {from: after, to: review}
  - {from: review, to: end}
"""


def test_map_writes_transformed_list_without_keeping_the_item():
    workflow = parse_workflow(MAPPED)
    done = execute(workflow, {"names": ["a", "b", "a"], "name": "keep"}, approvals={"review": True})
    assert done["status"] == "succeeded"
    assert done["context"]["flags"] == [True, False, True]
    assert done["context"]["name"] == "keep"
    assert done["context"]["once"] == "done"
    assert sum(1 for item in done["logs"] if item["node"] == "after") == 1
    each_log = next(item for item in done["logs"] if item["node"] == "each")
    assert each_log["output"]["count"] == 3
    assert each_log["output"]["context"] == {"flags": [True, False, True]}
    assert done["attempts"]["each"] == 1

    paused = execute(workflow, {"names": ["b"], "name": "keep"})
    assert paused["status"] == "paused"
    assert paused["context"]["flags"] == [False]
    assert paused["context"]["name"] == "keep"
    prior = {item["node"]: item["output"] for item in paused["logs"] if item["status"] == "succeeded"}
    resumed = execute(workflow, approvals={"review": True}, prior=prior)
    assert resumed["status"] == "succeeded"
    assert resumed["context"]["flags"] == [False]
    assert "name" not in resumed["context"]
    assert resumed["context"]["once"] == "done"

    empty = execute(workflow, {"names": [], "name": "keep"}, approvals={"review": True})
    assert empty["status"] == "succeeded"
    assert empty["context"]["flags"] == []
    assert empty["context"]["name"] == "keep"
    absent = execute(workflow, {"names": []}, approvals={"review": True})
    assert absent["context"]["flags"] == []
    assert "name" not in absent["context"]

    copied = parse_workflow(MAPPED.replace("name == 'a'", "name"))
    copied_done = execute(copied, {"names": ["a", "b"], "name": "keep"}, approvals={"review": True})
    assert copied_done["context"]["flags"] == ["a", "b"]
    assert copied_done["context"]["name"] == "keep"

    too_long = execute(workflow, {"names": ["a", "b", "c", "d"], "name": "keep"}, approvals={"review": True})
    assert too_long["status"] == "failed"
    assert too_long["error"] == "map 超过最大次数"
    assert localize_error(too_long["error"], "en") == "A map node exceeded its max iterations"
    assert "flags" not in too_long["context"]
    assert too_long["context"]["name"] == "keep"
    assert "once" not in too_long["context"]
    assert too_long["states"]["after"] == "pending"
    assert too_long["attempts"]["each"] == 0

    broken = parse_workflow(MAPPED.replace("name == 'a'", "missing"))
    failed = execute(broken, {"names": ["a", "b"], "name": "keep"}, approvals={"review": True})
    assert failed["status"] == "failed"
    assert "flags" not in failed["context"]
    assert failed["context"]["name"] == "keep"
    assert failed["attempts"]["each"] == 0
    assert "once" not in failed["context"]

    not_list = execute(workflow, {"names": "ab", "name": "keep"}, approvals={"review": True})
    assert not_list["status"] == "failed"
    assert "列表" in not_list["error"]
    assert not_list["context"]["name"] == "keep"
    missing = execute(workflow, {"name": "keep"}, approvals={"review": True})
    assert missing["status"] == "failed"
    assert "names" in missing["error"]

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert plan["network"] is False
    assert [step["type"] for step in plan["steps"]].count("map") == 1

    with pytest.raises(WorkflowError, match="1 到 20"):
        parse_workflow(MAPPED.replace("max: 3", "max: 21"))
    with pytest.raises(WorkflowError, match="1 到 20"):
        parse_workflow(MAPPED.replace("max: 3", "max: true"))
    with pytest.raises(WorkflowError, match="expression"):
        parse_workflow(MAPPED.replace('expression: "name == \'a\'"', 'expression: ""'))
    with pytest.raises(WorkflowError, match="同名"):
        parse_workflow(MAPPED.replace("item: name", "item: names"))
    with pytest.raises(WorkflowError, match="同名"):
        parse_workflow(MAPPED.replace("into: flags", "into: name"))
    with pytest.raises(WorkflowError, match="变量名"):
        parse_workflow(MAPPED.replace("list: names", "list: 1"))


VARS = """
name: assign
version: 1
nodes:
  - {id: start, type: start}
  - id: write
    type: vars
    config: {action: set, key: label, value: kept}
  - id: clear
    type: vars
    config: {action: unset, key: label}
  - id: missing
    type: vars
    config: {action: unset, key: absent}
  - {id: review, type: approval}
  - {id: end, type: end}
edges:
  - {from: start, to: write}
  - {from: write, to: clear}
  - {from: clear, to: missing}
  - {from: missing, to: review}
  - {from: review, to: end}
"""


def test_vars_sets_and_unsets_without_running_code():
    workflow = parse_workflow(VARS)
    paused = execute(workflow, {"label": "old", "other": 1})
    assert paused["status"] == "paused"
    assert "label" not in paused["context"]
    assert paused["context"]["other"] == 1
    clear_log = next(item for item in paused["logs"] if item["node"] == "clear")
    assert clear_log["output"]["removed"] is True
    missing_log = next(item for item in paused["logs"] if item["node"] == "missing")
    assert missing_log["output"] == {"unset": "absent", "removed": False}
    prior = {item["node"]: item["output"] for item in paused["logs"] if item["status"] == "succeeded"}
    resumed = execute(workflow, {"label": "old", "other": 1}, approvals={"review": True}, prior=prior)
    assert resumed["status"] == "succeeded"
    assert "label" not in resumed["context"]
    assert resumed["context"]["other"] == 1
    assert resumed["states"]["write"] == "succeeded"
    assert "write" not in [item["node"] for item in resumed["logs"]]

    kept = parse_workflow(VARS.replace(
        "  - id: clear\n    type: vars\n    config: {action: unset, key: label}\n",
        "",
    ).replace("  - {from: write, to: clear}\n  - {from: clear, to: missing}\n", "  - {from: write, to: missing}\n"))
    done = execute(kept, {})
    assert done["status"] == "paused"
    assert done["context"]["label"] == "kept"

    with pytest.raises(WorkflowError, match="action"):
        parse_workflow(VARS.replace("action: set", "action: run"))
    with pytest.raises(WorkflowError, match="变量名"):
        parse_workflow(VARS.replace("key: label", "key: 1", 1))
    with pytest.raises(WorkflowError, match="需要 value"):
        parse_workflow(VARS.replace("config: {action: set, key: label, value: kept}", "config: {action: set, key: label}"))
    with pytest.raises(WorkflowError, match="不能带 value"):
        parse_workflow(VARS.replace("config: {action: unset, key: label}", "config: {action: unset, key: label, value: x}"))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert [step["type"] for step in plan["steps"]].count("vars") == 3


TRY = """
name: guard
version: 1
nodes:
  - {id: start, type: start}
  - id: guard
    type: try
    config:
      expression: "label == 'ok'"
      into: passed
      error: reason
      retry: {max: 2}
  - id: good
    type: vars
    config: {action: set, key: via, value: good}
  - id: bad
    type: http
    config: {url: https://example.com/bad}
  - {id: review, type: approval}
  - {id: end, type: end}
edges:
  - {from: start, to: guard}
  - {from: guard, to: good, when: ok}
  - {from: guard, to: bad, when: error}
  - {from: good, to: review}
  - {from: bad, to: end}
  - {from: review, to: end}
"""


def test_try_catches_expression_errors_without_failing_the_run():
    calls = {"n": 0}

    def transport(method, url, timeout):
        calls["n"] += 1
        return {}

    workflow = parse_workflow(TRY)
    paused = execute(workflow, {"label": "ok", "reason": "stale"}, transport=transport, resolver=lambda host: ["93.184.216.34"])
    assert paused["status"] == "paused"
    assert paused["context"]["passed"] is True
    assert paused["context"]["via"] == "good"
    assert "reason" not in paused["context"]
    assert paused["states"]["bad"] == "pending"
    assert paused["attempts"]["guard"] == 1
    assert calls["n"] == 0
    guard_log = next(item for item in paused["logs"] if item["node"] == "guard")
    assert guard_log["output"]["caught"] is False
    assert guard_log["output"]["branch"] == "ok"
    prior = {item["node"]: item["output"] for item in paused["logs"] if item["status"] == "succeeded"}
    resumed = execute(
        workflow,
        {"label": "ok", "reason": "stale"},
        transport=transport,
        resolver=lambda host: ["93.184.216.34"],
        approvals={"review": True},
        prior=prior,
    )
    assert resumed["status"] == "succeeded"
    assert resumed["context"]["passed"] is True
    assert "reason" not in resumed["context"]
    assert calls["n"] == 0

    other = execute(workflow, {"label": "no", "reason": "stale"}, transport=transport, resolver=lambda host: ["93.184.216.34"])
    assert other["status"] == "paused"
    assert other["context"]["passed"] is False
    assert other["context"]["via"] == "good"
    assert "reason" not in other["context"]
    assert other["states"]["bad"] == "pending"
    assert calls["n"] == 0

    mismatch = parse_workflow(TRY.replace("label == 'ok'", "label > 0"))
    caught = execute(mismatch, {"label": "no"}, transport=transport, resolver=lambda host: ["93.184.216.34"])
    assert caught["status"] == "succeeded"
    assert caught["states"]["good"] == "skipped"
    assert caught["states"]["bad"] == "succeeded"
    assert "via" not in caught["context"]
    assert "类型不一致" in caught["context"]["reason"]
    assert caught["attempts"]["guard"] == 1
    assert calls["n"] == 1
    caught_log = next(item for item in caught["logs"] if item["node"] == "guard")
    assert caught_log["output"]["caught"] is True
    assert caught_log["output"]["branch"] == "error"

    missing = execute(workflow, {}, transport=transport, resolver=lambda host: ["93.184.216.34"])
    assert missing["status"] == "succeeded"
    assert missing["states"]["good"] == "skipped"
    assert "上下文没有变量" in missing["context"]["reason"]
    assert calls["n"] == 2

    with pytest.raises(WorkflowError, match="expression"):
        parse_workflow(TRY.replace('expression: "label == \'ok\'"', "expression: ''"))
    with pytest.raises(WorkflowError, match="同名"):
        parse_workflow(TRY.replace("into: passed", "into: reason"))
    with pytest.raises(WorkflowError, match="when"):
        parse_workflow(TRY.replace("when: ok", "when: true"))
    with pytest.raises(WorkflowError, match="不能重复"):
        parse_workflow(TRY.replace("{from: guard, to: bad, when: error}", "{from: guard, to: bad, when: ok}"))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert [step["type"] for step in plan["steps"]].count("try") == 1


JOIN = """
name: fan-in
version: 1
nodes:
  - {id: start, type: start}
  - id: left
    type: vars
    config: {action: set, key: left_ok, value: 1}
  - id: mid
    type: vars
    config: {action: set, key: mid_ok, value: 1}
  - id: right
    type: vars
    config: {action: set, key: right_ok, value: 1}
  - {id: join, type: join}
  - id: after
    type: vars
    config: {action: set, key: after_ok, value: 1}
  - {id: end, type: end}
edges:
  - {from: start, to: left}
  - {from: start, to: mid}
  - {from: left, to: join}
  - {from: mid, to: right}
  - {from: right, to: join}
  - {from: join, to: after}
  - {from: after, to: end}
"""


def test_join_waits_for_the_longer_branch():
    workflow = parse_workflow(JOIN)
    done = execute(workflow, {})
    assert done["status"] == "succeeded"
    assert done["context"]["left_ok"] == 1
    assert done["context"]["mid_ok"] == 1
    assert done["context"]["right_ok"] == 1
    assert done["context"]["after_ok"] == 1
    order = [item["node"] for item in done["logs"]]
    assert order.index("join") > order.index("left")
    assert order.index("join") > order.index("right")
    assert order.index("after") > order.index("join")
    joined = next(item for item in done["logs"] if item["node"] == "join")
    assert joined["output"]["arrived"] == ["left", "right"]
    assert joined["output"]["count"] == 2
    assert done["shell_executed"] is False

    broken = JOIN.replace(
        "  - id: right\n    type: vars\n    config: {action: set, key: right_ok, value: 1}\n",
        "  - id: right\n    type: assert\n    config: {expression: \"false\"}\n",
    )
    failed = execute(parse_workflow(broken), {})
    assert failed["status"] == "failed"
    assert failed["states"]["left"] == "succeeded"
    assert failed["states"]["join"] == "pending"
    assert failed["states"]["after"] == "pending"
    assert "after_ok" not in failed["context"]
    assert failed["context"]["left_ok"] == 1

    with pytest.raises(WorkflowError, match="两条入边"):
        parse_workflow(JOIN.replace("  - {from: right, to: join}\n", ""))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert plan["network"] is False
    names = [step["id"] for step in plan["steps"]]
    assert names.index("join") > names.index("left")
    assert names.index("join") > names.index("right")
    assert [step["type"] for step in plan["steps"]].count("join") == 1


MERGE = """
name: fold-context
version: 1
nodes:
  - {id: start, type: start}
  - id: fold
    type: merge
    config: {from: extra}
  - {id: end, type: end}
edges:
  - {from: start, to: fold}
  - {from: fold, to: end}
"""


def test_merge_writes_identifier_keys_and_skips_the_rest():
    workflow = parse_workflow(MERGE)
    done = execute(
        workflow,
        {
            "label": "old",
            "extra": {
                "label": "1 == 0",
                "n": 2,
                "ok": True,
                "bag": {"x": 1},
                "not-a-name": 9,
                "1bad": 3,
            },
        },
    )
    assert done["status"] == "succeeded"
    assert done["context"]["label"] == "1 == 0"
    assert done["context"]["n"] == 2
    assert done["context"]["ok"] is True
    assert done["context"]["bag"] == {"x": 1}
    assert done["context"]["extra"]["not-a-name"] == 9
    assert "not-a-name" not in done["context"]
    assert "1bad" not in done["context"]
    folded = next(item for item in done["logs"] if item["node"] == "fold")
    assert folded["output"]["merged"] == ["label", "n", "ok", "bag"]
    assert folded["output"]["count"] == 4
    assert done["shell_executed"] is False

    empty = execute(workflow, {"extra": {}, "label": "old"})
    assert empty["status"] == "succeeded"
    assert empty["context"]["label"] == "old"
    assert next(item for item in empty["logs"] if item["node"] == "fold")["output"]["count"] == 0

    missing = execute(workflow, {"label": "old"})
    assert missing["status"] == "failed"
    assert missing["context"]["label"] == "old"
    assert "n" not in missing["context"]
    assert "上下文没有变量 extra" in missing["error"]

    bad = execute(workflow, {"extra": ["a"], "label": "old"})
    assert bad["status"] == "failed"
    assert bad["context"]["label"] == "old"
    assert "必须是映射" in bad["error"]

    resumed = execute(workflow, {"extra": {}}, prior={"fold": {"context": {"label": "kept"}}})
    assert resumed["status"] == "succeeded"
    assert resumed["context"]["label"] == "kept"
    assert resumed["states"]["fold"] == "succeeded"

    with pytest.raises(WorkflowError, match="变量名"):
        parse_workflow(MERGE.replace("from: extra", "from: bad-name"))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert plan["network"] is False
    assert [step["type"] for step in plan["steps"]].count("merge") == 1
    assert localize_error("merge 的 from 必须是映射", "en") == "A merge from value must be a mapping"


THROTTLE = """
name: keep-head
version: 1
nodes:
  - {id: start, type: start}
  - id: gate
    type: throttle
    config: {list: items, into: head, max: 2}
  - {id: end, type: end}
edges:
  - {from: start, to: gate}
  - {from: gate, to: end}
"""


def test_throttle_keeps_the_first_items_and_drops_the_rest():
    workflow = parse_workflow(THROTTLE)
    done = execute(workflow, {"items": ["1 == 0", 2, {"n": 3}, 4], "head": ["old"]})
    assert done["status"] == "succeeded"
    assert done["context"]["items"] == ["1 == 0", 2, {"n": 3}, 4]
    assert done["context"]["head"] == ["1 == 0", 2]
    gated = next(item for item in done["logs"] if item["node"] == "gate")
    assert gated["output"]["kept"] == 2
    assert gated["output"]["dropped"] == 2
    assert done["shell_executed"] is False

    short = execute(workflow, {"items": [1]})
    assert short["status"] == "succeeded"
    assert short["context"]["head"] == [1]
    assert next(item for item in short["logs"] if item["node"] == "gate")["output"]["dropped"] == 0

    empty = execute(workflow, {"items": []})
    assert empty["status"] == "succeeded"
    assert empty["context"]["head"] == []

    missing = execute(workflow, {"head": ["old"]})
    assert missing["status"] == "failed"
    assert missing["context"]["head"] == ["old"]
    assert "上下文没有变量 items" in missing["error"]

    bad = execute(workflow, {"items": {"a": 1}, "head": ["old"]})
    assert bad["status"] == "failed"
    assert bad["context"]["head"] == ["old"]
    assert "必须是列表" in bad["error"]

    resumed = execute(workflow, {"items": [9]}, prior={"gate": {"context": {"head": ["kept"]}}})
    assert resumed["status"] == "succeeded"
    assert resumed["context"]["head"] == ["kept"]
    assert resumed["states"]["gate"] == "succeeded"

    with pytest.raises(WorkflowError, match="同名"):
        parse_workflow(THROTTLE.replace("into: head", "into: items"))
    with pytest.raises(WorkflowError, match="1 到 20"):
        parse_workflow(THROTTLE.replace("max: 2", "max: true"))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert plan["network"] is False
    assert [step["type"] for step in plan["steps"]].count("throttle") == 1
    assert localize_error("throttle 的 list 必须是列表", "en") == "A throttle list must be a list"


CHOICE = """
name: pick-one
version: 1
nodes:
  - {id: start, type: start}
  - id: pick
    type: choice
    config: {list: items, into: picked, index: 1}
  - {id: end, type: end}
edges:
  - {from: start, to: pick}
  - {from: pick, to: end}
"""


def test_choice_picks_by_index_or_at_random(monkeypatch):
    workflow = parse_workflow(CHOICE)
    done = execute(workflow, {"items": ["1 == 0", {"n": 2}, 3], "picked": "old"})
    assert done["status"] == "succeeded"
    assert done["context"]["items"] == ["1 == 0", {"n": 2}, 3]
    assert done["context"]["picked"] == {"n": 2}
    picked = next(item for item in done["logs"] if item["node"] == "pick")
    assert picked["output"]["index"] == 1
    assert done["shell_executed"] is False

    missing = execute(workflow, {"picked": "old"})
    assert missing["status"] == "failed"
    assert missing["context"]["picked"] == "old"
    assert "上下文没有变量 items" in missing["error"]

    bad = execute(workflow, {"items": "ab", "picked": "old"})
    assert bad["status"] == "failed"
    assert bad["context"]["picked"] == "old"
    assert "必须是列表" in bad["error"]

    empty = execute(workflow, {"items": [], "picked": "old"})
    assert empty["status"] == "failed"
    assert empty["context"]["picked"] == "old"
    assert "不能为空" in empty["error"]

    over = execute(parse_workflow(CHOICE.replace("index: 1", "index: 3")), {"items": [1], "picked": "old"})
    assert over["status"] == "failed"
    assert over["context"]["picked"] == "old"
    assert "超出列表" in over["error"]

    random_flow = parse_workflow(CHOICE.replace("index: 1", "index: null").replace(", index: null", ""))
    monkeypatch.setattr("workflow_hub.engine.random.randrange", lambda n: 0)
    rolled = execute(random_flow, {"items": ["a", "b"]})
    assert rolled["status"] == "succeeded"
    assert rolled["context"]["picked"] == "a"
    assert next(item for item in rolled["logs"] if item["node"] == "pick")["output"]["index"] == 0

    resumed = execute(workflow, {"items": [9]}, prior={"pick": {"context": {"picked": "kept"}}})
    assert resumed["status"] == "succeeded"
    assert resumed["context"]["picked"] == "kept"

    with pytest.raises(WorkflowError, match="同名"):
        parse_workflow(CHOICE.replace("into: picked", "into: items"))
    with pytest.raises(WorkflowError, match="非负整数"):
        parse_workflow(CHOICE.replace("index: 1", "index: true"))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert [step["type"] for step in plan["steps"]].count("choice") == 1
    assert localize_error("choice 的 index 超出列表", "en") == "A choice index is outside the list"


COALESCE = """
name: first-value
version: 1
nodes:
  - {id: start, type: start}
  - id: pick
    type: coalesce
    config:
      from: [missing, empty, zero, text]
      into: picked
  - {id: end, type: end}
edges:
  - {from: start, to: pick}
  - {from: pick, to: end}
"""


def test_coalesce_keeps_the_first_present_value_including_zero():
    workflow = parse_workflow(COALESCE)
    done = execute(workflow, {"empty": None, "zero": 0, "text": "1 == 0", "picked": "old"})
    assert done["status"] == "succeeded"
    assert done["context"]["picked"] == 0
    assert done["context"]["text"] == "1 == 0"
    picked = next(item for item in done["logs"] if item["node"] == "pick")
    assert picked["output"]["found"] is True
    assert picked["output"]["from"] == "zero"
    assert done["shell_executed"] is False

    blank = execute(workflow, {"empty": None, "zero": None, "text": ""})
    assert blank["status"] == "succeeded"
    assert blank["context"]["picked"] == ""
    assert next(item for item in blank["logs"] if item["node"] == "pick")["output"]["from"] == "text"

    flag = execute(workflow, {"empty": None, "zero": False, "text": "later"})
    assert flag["context"]["picked"] is False

    none = execute(workflow, {"empty": None, "picked": "old"})
    assert none["status"] == "succeeded"
    assert none["context"]["picked"] is None
    assert next(item for item in none["logs"] if item["node"] == "pick")["output"]["found"] is False

    resumed = execute(workflow, {}, prior={"pick": {"context": {"picked": "kept"}}})
    assert resumed["status"] == "succeeded"
    assert resumed["context"]["picked"] == "kept"

    with pytest.raises(WorkflowError, match="不能重复"):
        parse_workflow(COALESCE.replace("from: [missing, empty, zero, text]", "from: [zero, zero]"))
    with pytest.raises(WorkflowError, match="同名"):
        parse_workflow(COALESCE.replace("into: picked", "into: zero"))
    with pytest.raises(WorkflowError, match="变量名"):
        parse_workflow(COALESCE.replace("from: [missing, empty, zero, text]", "from: [bad-name]"))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert [step["type"] for step in plan["steps"]].count("coalesce") == 1
    assert localize_error("coalesce 的 from 不能重复", "en") == "A coalesce from list cannot repeat a name"


EMIT = """
name: event-log
version: 1
nodes:
  - {id: start, type: start}
  - id: note
    type: emit
    config: {into: events, message: "1 == 0"}
  - {id: end, type: end}
edges:
  - {from: start, to: note}
  - {from: note, to: end}
"""


def test_emit_appends_a_literal_message_to_the_log():
    workflow = parse_workflow(EMIT)
    done = execute(workflow, {"events": ["start"]})
    assert done["status"] == "succeeded"
    assert done["context"]["events"] == ["start", "1 == 0"]
    noted = next(item for item in done["logs"] if item["node"] == "note")
    assert noted["output"]["emitted"] == "1 == 0"
    assert noted["output"]["count"] == 2
    assert done["shell_executed"] is False

    fresh = execute(workflow, {})
    assert fresh["status"] == "succeeded"
    assert fresh["context"]["events"] == ["1 == 0"]

    bad = execute(workflow, {"events": "log"})
    assert bad["status"] == "failed"
    assert bad["context"]["events"] == "log"
    assert "必须是列表" in bad["error"]

    resumed = execute(workflow, {}, prior={"note": {"context": {"events": ["kept"]}}})
    assert resumed["status"] == "succeeded"
    assert resumed["context"]["events"] == ["kept"]

    with pytest.raises(WorkflowError, match="非空字符串"):
        parse_workflow(EMIT.replace('message: "1 == 0"', 'message: "   "'))
    with pytest.raises(WorkflowError, match="变量名"):
        parse_workflow(EMIT.replace("into: events", "into: bad-name"))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert [step["type"] for step in plan["steps"]].count("emit") == 1
    assert localize_error("emit 的 into 必须是列表", "en") == "An emit into value must be a list"


FILTER = """
name: keep-positive
version: 1
nodes:
  - {id: start, type: start}
  - id: keep
    type: filter
    config:
      list: nums
      item: n
      max: 4
      into: kept
      expression: "n > 0"
  - id: after
    type: script
    config: {action: set, key: once, value: done}
  - {id: end, type: end}
edges:
  - {from: start, to: keep}
  - {from: keep, to: after}
  - {from: after, to: end}
"""


def test_filter_keeps_items_whose_expression_is_true():
    workflow = parse_workflow(FILTER)
    done = execute(workflow, {"nums": [1, 0, 2, -3], "n": "old", "kept": ["stale"]})
    assert done["status"] == "succeeded"
    assert done["context"]["nums"] == [1, 0, 2, -3]
    assert done["context"]["kept"] == [1, 2]
    assert done["context"]["n"] == "old"
    assert done["context"]["once"] == "done"
    assert sum(1 for item in done["logs"] if item["node"] == "after") == 1
    kept = next(item for item in done["logs"] if item["node"] == "keep")
    assert kept["output"]["count"] == 2
    assert kept["output"]["context"] == {"kept": [1, 2]}
    assert done["shell_executed"] is False

    empty = execute(workflow, {"nums": [], "n": "old"})
    assert empty["status"] == "succeeded"
    assert empty["context"]["kept"] == []
    assert empty["context"]["n"] == "old"

    absent = execute(workflow, {"nums": []})
    assert absent["context"]["kept"] == []
    assert "n" not in absent["context"]

    missing = execute(workflow, {"n": "old", "kept": ["stale"]})
    assert missing["status"] == "failed"
    assert "kept" not in missing["context"] or missing["context"]["kept"] == ["stale"]
    assert missing["context"]["kept"] == ["stale"]
    assert missing["context"]["n"] == "old"
    assert "上下文没有变量 nums" in missing["error"]

    bad = execute(workflow, {"nums": 1, "kept": ["stale"], "n": "old"})
    assert bad["status"] == "failed"
    assert bad["context"]["kept"] == ["stale"]
    assert bad["context"]["n"] == "old"

    too_long = execute(workflow, {"nums": [1, 2, 3, 4, 5], "kept": ["stale"], "n": "old"})
    assert too_long["status"] == "failed"
    assert too_long["context"]["kept"] == ["stale"]
    assert too_long["context"]["n"] == "old"
    assert too_long["error"] == "filter 超过最大次数"

    broken = parse_workflow(FILTER.replace('expression: "n > 0"', 'expression: "n > label"'))
    failed = execute(broken, {"nums": [1], "label": "x", "kept": ["stale"], "n": "old"})
    assert failed["status"] == "failed"
    assert failed["context"]["kept"] == ["stale"]
    assert failed["context"]["n"] == "old"
    assert "比较的类型不一致" in failed["error"]

    with pytest.raises(WorkflowError, match="expression"):
        parse_workflow(FILTER.replace('expression: "n > 0"', 'expression: ""'))
    with pytest.raises(WorkflowError, match="同名"):
        parse_workflow(FILTER.replace("item: n", "item: nums"))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert plan["network"] is False
    assert [step["type"] for step in plan["steps"]].count("filter") == 1
    assert localize_error("filter 超过最大次数", "en") == "A filter node exceeded its max iterations"


PASS = """
name: skip
version: 1
nodes:
  - {id: start, type: start}
  - id: hold
    type: pass
    config: {note: "1 == 0"}
  - id: after
    type: script
    config: {action: set, key: once, value: done}
  - {id: end, type: end}
edges:
  - {from: start, to: hold}
  - {from: hold, to: after}
  - {from: after, to: end}
"""


def test_pass_node_keeps_context_and_does_not_execute_the_note():
    workflow = parse_workflow(PASS)
    done = execute(workflow, {"kept": ["stale"], "flag": False})
    assert done["status"] == "succeeded"
    assert done["context"]["kept"] == ["stale"]
    assert done["context"]["flag"] is False
    assert done["context"]["once"] == "done"
    assert sum(1 for item in done["logs"] if item["node"] == "after") == 1
    held = next(item for item in done["logs"] if item["node"] == "hold")
    assert held["output"] == {"passed": True, "note": "1 == 0"}
    assert done["shell_executed"] is False

    bare = parse_workflow(PASS.replace("    config: {note: \"1 == 0\"}\n", ""))
    quiet = execute(bare, {"kept": 1})
    assert quiet["status"] == "succeeded"
    assert quiet["context"]["kept"] == 1
    assert next(item for item in quiet["logs"] if item["node"] == "hold")["output"] == {"passed": True}

    with pytest.raises(WorkflowError, match="80"):
        parse_workflow(PASS.replace('note: "1 == 0"', "note: 1"))
    with pytest.raises(WorkflowError, match="80"):
        parse_workflow(PASS.replace('note: "1 == 0"', 'note: "' + ("x" * 81) + '"'))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert [step["type"] for step in plan["steps"]].count("pass") == 1
    assert localize_error("pass 的 note 必须是一行不超过 80 个字符的文字", "en") == "A pass note must be one line of at most 80 characters"


TRACE = """
name: trace-run
version: 1
nodes:
  - {id: start, type: start}
  - id: mark
    type: trace
    config: {message: "1 == 0"}
  - id: again
    type: trace
    config: {message: kept}
  - id: after
    type: script
    config: {action: set, key: once, value: done}
  - {id: end, type: end}
edges:
  - {from: start, to: mark}
  - {from: mark, to: again}
  - {from: again, to: after}
  - {from: after, to: end}
"""


def test_trace_records_a_literal_line_without_changing_context():
    workflow = parse_workflow(TRACE)
    done = execute(workflow, {"kept": ["stale"], "flag": False})
    assert done["status"] == "succeeded"
    assert done["trace"] == ["1 == 0", "kept"]
    assert done["context"]["kept"] == ["stale"]
    assert done["context"]["flag"] is False
    assert done["context"]["once"] == "done"
    assert "trace" not in done["context"]
    assert sum(1 for item in done["logs"] if item["node"] == "after") == 1
    marked = next(item for item in done["logs"] if item["node"] == "mark")
    assert marked["output"] == {"traced": "1 == 0"}
    assert done["shell_executed"] is False

    with pytest.raises(WorkflowError, match="200"):
        parse_workflow(TRACE.replace('message: "1 == 0"', 'message: "   "'))
    with pytest.raises(WorkflowError, match="200"):
        parse_workflow(TRACE.replace('message: "1 == 0"', "message: 1"))
    with pytest.raises(WorkflowError, match="200"):
        parse_workflow(TRACE.replace('message: "1 == 0"', 'message: "' + ("x" * 201) + '"'))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert plan["network"] is False
    assert [step["type"] for step in plan["steps"]].count("trace") == 2
    assert localize_error("trace 的 message 必须是一行不超过 200 个字符的非空文字", "en") == (
        "A trace message must be one non-empty line of at most 200 characters"
    )


BREAK = """
name: stop-early
version: 1
nodes:
  - {id: start, type: start}
  - id: each
    type: foreach
    config:
      list: nums
      item: n
      max: 5
      into: kept
      expression: "n"
      break: "n > 2"
  - id: after
    type: script
    config: {action: set, key: once, value: done}
  - {id: end, type: end}
edges:
  - {from: start, to: each}
  - {from: each, to: after}
  - {from: after, to: end}
"""


def test_foreach_break_stops_before_the_matching_item():
    workflow = parse_workflow(BREAK)
    done = execute(workflow, {"nums": [1, 2, 9, "bad"], "n": "old", "kept": ["stale"]})
    assert done["status"] == "succeeded"
    assert done["context"]["kept"] == [1, 2]
    assert done["context"]["nums"] == [1, 2, 9, "bad"]
    assert done["context"]["n"] == 9
    assert done["context"]["once"] == "done"
    assert sum(1 for item in done["logs"] if item["node"] == "after") == 1
    each_log = next(item for item in done["logs"] if item["node"] == "each")
    assert each_log["output"]["stopped"] is True
    assert each_log["output"]["count"] == 2
    assert done["shell_executed"] is False

    first = execute(workflow, {"nums": [3], "n": "old", "kept": ["stale"]})
    assert first["status"] == "succeeded"
    assert first["context"]["kept"] == []
    assert first["context"]["n"] == 3

    whole = execute(workflow, {"nums": [1, 2], "n": "old"})
    assert whole["status"] == "succeeded"
    assert whole["context"]["kept"] == [1, 2]
    assert whole["context"]["n"] == 2
    assert next(item for item in whole["logs"] if item["node"] == "each")["output"]["stopped"] is False

    broken = parse_workflow(BREAK.replace('break: "n > 2"', 'break: "n > label"'))
    failed = execute(broken, {"nums": [1], "label": "x", "kept": ["stale"], "n": "old"})
    assert failed["status"] == "failed"
    assert failed["context"]["kept"] == ["stale"]
    assert failed["context"]["n"] == "old"

    with pytest.raises(WorkflowError, match="break"):
        parse_workflow(BREAK.replace('break: "n > 2"', 'break: "   "'))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert localize_error("foreach 的 break 必须是非空字符串", "en") == "A foreach break expression must be a non-empty string"


DEBOUNCE = """
name: collapse
version: 1
nodes:
  - {id: start, type: start}
  - id: fold
    type: debounce
    config: {list: items, into: kept}
  - id: after
    type: script
    config: {action: set, key: once, value: done}
  - {id: end, type: end}
edges:
  - {from: start, to: fold}
  - {from: fold, to: after}
  - {from: after, to: end}
"""


def test_debounce_collapses_only_adjacent_equal_items():
    workflow = parse_workflow(DEBOUNCE)
    done = execute(workflow, {"items": [1, 1, True, 1, "a", "a", "b"], "kept": ["stale"]})
    assert done["status"] == "succeeded"
    assert done["context"]["items"] == [1, 1, True, 1, "a", "a", "b"]
    assert done["context"]["kept"] == [1, True, 1, "a", "b"]
    assert done["context"]["once"] == "done"
    folded = next(item for item in done["logs"] if item["node"] == "fold")
    assert folded["output"]["kept"] == 5
    assert folded["output"]["dropped"] == 2
    assert done["shell_executed"] is False

    empty = execute(workflow, {"items": []})
    assert empty["status"] == "succeeded"
    assert empty["context"]["kept"] == []

    missing = execute(workflow, {"kept": ["stale"]})
    assert missing["status"] == "failed"
    assert missing["context"]["kept"] == ["stale"]
    assert "上下文没有变量 items" in missing["error"]

    bad = execute(workflow, {"items": 1, "kept": ["stale"]})
    assert bad["status"] == "failed"
    assert bad["context"]["kept"] == ["stale"]

    resumed = execute(workflow, {}, prior={"fold": {"context": {"kept": [1, 2]}}})
    assert resumed["status"] == "succeeded"
    assert resumed["context"]["kept"] == [1, 2]

    with pytest.raises(WorkflowError, match="同名"):
        parse_workflow(DEBOUNCE.replace("into: kept", "into: items"))
    with pytest.raises(WorkflowError, match="变量名"):
        parse_workflow(DEBOUNCE.replace("list: items", "list: bad-name"))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert [step["type"] for step in plan["steps"]].count("debounce") == 1
    assert localize_error("debounce 的 list 必须是列表", "en") == "A debounce list must be a list"


CLAMP = """
name: bound
version: 1
nodes:
  - {id: start, type: start}
  - id: bound
    type: clamp
    config: {from: raw, into: kept, min: 0, max: 3}
  - id: after
    type: script
    config: {action: set, key: once, value: done}
  - {id: end, type: end}
edges:
  - {from: start, to: bound}
  - {from: bound, to: after}
  - {from: after, to: end}
"""


def test_clamp_limits_an_integer_and_rejects_other_types():
    workflow = parse_workflow(CLAMP)
    high = execute(workflow, {"raw": 10, "kept": "stale"})
    assert high["status"] == "succeeded"
    assert high["context"]["raw"] == 10
    assert high["context"]["kept"] == 3
    assert high["context"]["once"] == "done"
    assert next(item for item in high["logs"] if item["node"] == "bound")["output"]["clamped"] == 3

    low = execute(workflow, {"raw": -4})
    assert low["status"] == "succeeded"
    assert low["context"]["kept"] == 0
    assert low["context"]["raw"] == -4

    inside = execute(workflow, {"raw": 2})
    assert inside["context"]["kept"] == 2
    assert inside["shell_executed"] is False

    flag = execute(workflow, {"raw": True, "kept": "stale"})
    assert flag["status"] == "failed"
    assert flag["context"]["kept"] == "stale"
    assert flag["context"]["raw"] is True

    decimal = execute(workflow, {"raw": 1.5, "kept": "stale"})
    assert decimal["status"] == "failed"
    assert decimal["context"]["kept"] == "stale"

    missing = execute(workflow, {"kept": "stale"})
    assert missing["status"] == "failed"
    assert missing["context"]["kept"] == "stale"

    resumed = execute(workflow, {}, prior={"bound": {"context": {"kept": 1}}})
    assert resumed["status"] == "succeeded"
    assert resumed["context"]["kept"] == 1

    with pytest.raises(WorkflowError, match="大于"):
        parse_workflow(CLAMP.replace("min: 0", "min: 4"))
    with pytest.raises(WorkflowError, match="整数"):
        parse_workflow(CLAMP.replace("min: 0", "min: true"))
    with pytest.raises(WorkflowError, match="同名"):
        parse_workflow(CLAMP.replace("into: kept", "into: raw"))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert [step["type"] for step in plan["steps"]].count("clamp") == 1
    assert localize_error("clamp 的值必须是整数", "en") == "A clamp value must be an integer"


LENGTH = """
name: count
version: 1
nodes:
  - {id: start, type: start}
  - id: count
    type: length
    config: {list: items, into: kept}
  - id: after
    type: script
    config: {action: set, key: once, value: done}
  - {id: end, type: end}
edges:
  - {from: start, to: count}
  - {from: count, to: after}
  - {from: after, to: end}
"""


def test_length_writes_the_list_size_without_executing_items():
    workflow = parse_workflow(LENGTH)
    done = execute(workflow, {"items": [1, "1 == 0", True], "kept": "stale"})
    assert done["status"] == "succeeded"
    assert done["context"]["items"] == [1, "1 == 0", True]
    assert done["context"]["kept"] == 3
    assert done["context"]["once"] == "done"
    assert next(item for item in done["logs"] if item["node"] == "count")["output"]["length"] == 3
    assert done["shell_executed"] is False

    empty = execute(workflow, {"items": []})
    assert empty["status"] == "succeeded"
    assert empty["context"]["kept"] == 0

    missing = execute(workflow, {"kept": "stale"})
    assert missing["status"] == "failed"
    assert missing["context"]["kept"] == "stale"

    bad = execute(workflow, {"items": "abc", "kept": "stale"})
    assert bad["status"] == "failed"
    assert bad["context"]["kept"] == "stale"
    assert bad["context"]["items"] == "abc"

    resumed = execute(workflow, {}, prior={"count": {"context": {"kept": 4}}})
    assert resumed["status"] == "succeeded"
    assert resumed["context"]["kept"] == 4

    with pytest.raises(WorkflowError, match="同名"):
        parse_workflow(LENGTH.replace("into: kept", "into: items"))
    with pytest.raises(WorkflowError, match="变量名"):
        parse_workflow(LENGTH.replace("list: items", "list: bad-name"))

    plan = dry_run(workflow)
    assert plan["executed"] is False
    assert plan["network"] is False
    assert [step["type"] for step in plan["steps"]].count("length") == 1
    assert localize_error("length 的 list 必须是列表", "en") == "A length list must be a list"
