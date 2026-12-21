"""执行 YAML 工作流。Shell 默认不执行，HTTP 默认拒绝内网地址。"""

from __future__ import annotations

import ipaddress
import json
import random
import re
from collections import defaultdict
from urllib.parse import urlparse

import yaml

from workflow_hub.expr import ExprError, Parser, evaluate

MAX_CONTEXT_BYTES = 16384
KNOWN = {"start", "end", "http", "script", "condition", "switch", "foreach", "map", "filter", "assert", "vars", "try", "join", "merge", "throttle", "choice", "coalesce", "emit", "pass", "trace", "debounce", "clamp", "length", "delay", "approval", "shell", "agent"}
_MISSING = object()


class WorkflowError(ValueError):
    pass


class SecurityError(WorkflowError):
    pass


class NodeFailed(WorkflowError):
    pass


def parse_workflow(text: str) -> dict:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        location = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise WorkflowError(f"Invalid YAML{location}") from exc
    validate(data)
    return data


def validate(data: dict) -> None:
    if not isinstance(data, dict):
        raise WorkflowError("工作流必须是映射")
    version = data.get("version")
    if type(version) is not int or version != 1:
        raise WorkflowError("只接受 version: 1")
    if not isinstance(data.get("name"), str) or not data["name"].strip():
        raise WorkflowError("工作流需要名称")
    nodes = data.get("nodes") or []
    edges = data.get("edges", [])
    if edges is None:
        edges = []
    if not isinstance(edges, list):
        raise WorkflowError("edges 必须是列表")
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= 100:
        raise WorkflowError("节点数量必须在 1 到 100")
    ids = []
    types = {}
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"]:
            raise WorkflowError("节点 id 必须是非空字符串")
        if not isinstance(node.get("type"), str) or node["type"] not in KNOWN:
            raise WorkflowError(f"未知节点类型 {node.get('type')}")
        config = node.get("config")
        if config is None:
            config = {}
        if not isinstance(config, dict):
            raise WorkflowError("config must be a mapping")
        policy = config.get("retry")
        if policy is None:
            policy = {}
        if not isinstance(policy, dict):
            raise WorkflowError("retry must be a mapping")
        raw = policy.get("max")
        if raw is None:
            raw = 0
        if type(raw) is not int and not isinstance(raw, str):
            raise WorkflowError("retry.max must be an integer")
        try:
            retry = int(raw)
        except ValueError as exc:
            raise WorkflowError("retry.max must be an integer") from exc
        if retry < 0 or retry > 5:
            raise WorkflowError("重试次数必须在 0 到 5")
        timeout = config.get("timeout_seconds", 30)
        if not isinstance(timeout, (int, float)) or not 0 < float(timeout) <= 300:
            raise WorkflowError("timeout_seconds 必须大于 0 且不超过 300")
        if node.get("type") == "switch":
            expression = config.get("expression")
            if not isinstance(expression, str) or not expression.strip():
                raise WorkflowError("switch 需要 expression")
        if node.get("type") == "foreach":
            _check_foreach(config)
        if node.get("type") == "assert":
            _check_assert(config)
        if node.get("type") == "map":
            _check_map(config)
        if node.get("type") == "filter":
            _check_filter(config)
        if node.get("type") == "vars":
            _check_vars(config)
        if node.get("type") == "try":
            _check_try(config)
        if node.get("type") == "merge":
            _check_merge(config)
        if node.get("type") == "throttle":
            _check_throttle(config)
        if node.get("type") == "choice":
            _check_choice(config)
        if node.get("type") == "coalesce":
            _check_coalesce(config)
        if node.get("type") == "emit":
            _check_emit(config)
        if node.get("type") == "pass":
            _check_pass(config)
        if node.get("type") == "trace":
            _check_trace(config)
        if node.get("type") == "debounce":
            _check_debounce(config)
        if node.get("type") == "clamp":
            _check_clamp(config)
        if node.get("type") == "length":
            _check_length(config)
        ids.append(node["id"])
        types[node["id"]] = node["type"]
    if len(ids) != len(set(ids)):
        raise WorkflowError("节点 id 不能重复")
    declared = data.get("inputs")
    if declared is None:
        declared = []
    if not isinstance(declared, list):
        raise WorkflowError("inputs 必须是列表")
    input_names = []
    for item in declared:
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name.isidentifier():
            raise WorkflowError("输入名称必须是合法标识符")
        if "required" in item and not isinstance(item["required"], bool):
            raise WorkflowError("input required must be a boolean")
        input_names.append(name)
    if len(input_names) != len(set(input_names)):
        raise WorkflowError("输入名称不能重复")
    if sum(1 for node in nodes if node["type"] == "start") != 1:
        raise WorkflowError("必须有且只有一个 start")
    if not any(node["type"] == "end" for node in nodes):
        raise WorkflowError("至少要有一个 end")
    known = set(ids)
    graph = {item: [] for item in ids}
    for edge in edges:
        if not isinstance(edge, dict):
            raise WorkflowError("边必须是包含 from 和 to 的映射")
        source = edge.get("from")
        target = edge.get("to")
        if not isinstance(source, str) or not isinstance(target, str):
            raise WorkflowError("边的 from 和 to 必须是节点 id 字符串")
        if source not in known or target not in known:
            raise WorkflowError("边引用了不存在的节点")
        when = edge.get("when")
        if types[source] == "switch":
            edge["when"] = _switch_label(when)
        elif types[source] == "try":
            edge["when"] = _try_label(when)
        else:
            if when is True:
                edge["when"] = "true"
            elif when is False:
                edge["when"] = "false"
            when = edge.get("when")
            if when not in (None, "true", "false"):
                raise WorkflowError("边的 when 只能是 true 或 false")
        graph[source].append(target)
    grouped = defaultdict(list)
    for edge in edges:
        if types[edge["from"]] == "switch":
            grouped[edge["from"]].append(edge.get("when"))
    for labels in grouped.values():
        if sum(label is None for label in labels) > 1:
            raise WorkflowError("switch 只能有一条默认边")
        concrete = [label for label in labels if label is not None]
        if len(concrete) != len(set(concrete)):
            raise WorkflowError("switch 的匹配值不能重复")
    grouped_try = defaultdict(list)
    for edge in edges:
        if types[edge["from"]] == "try":
            grouped_try[edge["from"]].append(edge.get("when"))
    for labels in grouped_try.values():
        if sum(label is None for label in labels) > 1:
            raise WorkflowError("try 只能有一条默认边")
        concrete = [label for label in labels if label is not None]
        if len(concrete) != len(set(concrete)):
            raise WorkflowError("try 的 ok 和 error 边不能重复")
    incoming_count = defaultdict(int)
    for edge in edges:
        incoming_count[edge["to"]] += 1
    for node in nodes:
        if node["type"] == "join" and incoming_count[node["id"]] < 2:
            raise WorkflowError("join 至少要有两条入边")
    if _cycle(graph):
        raise WorkflowError("工作流不允许循环")


def _cycle(graph: dict) -> bool:
    color = {}

    def walk(node: str) -> bool:
        color[node] = 1
        for nxt in graph[node]:
            if color.get(nxt) == 1 or (color.get(nxt) != 2 and walk(nxt)):
                return True
        color[node] = 2
        return False

    return any(walk(node) for node in graph if color.get(node) != 2)


def _identifier(name) -> bool:
    return isinstance(name, str) and name.isidentifier()


def _check_foreach(config: dict) -> None:
    """列表、当前项和可选结果都是变量名。max 是这个节点内部循环的上限。"""
    if not _identifier(config.get("list")):
        raise WorkflowError("foreach 的 list 必须是变量名")
    if not _identifier(config.get("item")):
        raise WorkflowError("foreach 的 item 必须是变量名")
    if config.get("item") == config.get("list"):
        raise WorkflowError("foreach 的 item 不能和 list 同名")
    into = config.get("into")
    if into is not None:
        if not _identifier(into):
            raise WorkflowError("foreach 的 into 必须是变量名")
        if into in {config.get("list"), config.get("item")}:
            raise WorkflowError("foreach 的 into 不能和 list 或 item 同名")
    maximum = config.get("max")
    if isinstance(maximum, bool) or not isinstance(maximum, int) or not 1 <= maximum <= 20:
        raise WorkflowError("foreach 的 max 必须是 1 到 20 的整数")
    expression = config.get("expression")
    if expression is not None:
        if not isinstance(expression, str) or not expression.strip():
            raise WorkflowError("foreach 的 expression 必须是非空字符串")
        try:
            Parser(expression).parse()
        except ExprError as exc:
            raise WorkflowError(str(exc)) from exc
    brake = config.get("break")
    if brake is None:
        return
    if not isinstance(brake, str) or not brake.strip():
        raise WorkflowError("foreach 的 break 必须是非空字符串")
    try:
        Parser(brake).parse()
    except ExprError as exc:
        raise WorkflowError(str(exc)) from exc


def _check_map(config: dict) -> None:
    """把列表逐项变成新列表。表达式必填，结果只写入 into，循环变量不留在上下文里。"""
    if not _identifier(config.get("list")):
        raise WorkflowError("map 的 list 必须是变量名")
    if not _identifier(config.get("item")):
        raise WorkflowError("map 的 item 必须是变量名")
    if config.get("item") == config.get("list"):
        raise WorkflowError("map 的 item 不能和 list 同名")
    if not _identifier(config.get("into")):
        raise WorkflowError("map 的 into 必须是变量名")
    if config.get("into") in {config.get("list"), config.get("item")}:
        raise WorkflowError("map 的 into 不能和 list 或 item 同名")
    maximum = config.get("max")
    if isinstance(maximum, bool) or not isinstance(maximum, int) or not 1 <= maximum <= 20:
        raise WorkflowError("map 的 max 必须是 1 到 20 的整数")
    expression = config.get("expression")
    if not isinstance(expression, str) or not expression.strip():
        raise WorkflowError("map 需要 expression")
    try:
        Parser(expression).parse()
    except ExprError as exc:
        raise WorkflowError(str(exc)) from exc


def _check_filter(config: dict) -> None:
    """按表达式留下列表里的项。表达式失败或超过 max 时不写入 into，循环变量也不留下。"""
    if not _identifier(config.get("list")):
        raise WorkflowError("filter 的 list 必须是变量名")
    if not _identifier(config.get("item")):
        raise WorkflowError("filter 的 item 必须是变量名")
    if config.get("item") == config.get("list"):
        raise WorkflowError("filter 的 item 不能和 list 同名")
    if not _identifier(config.get("into")):
        raise WorkflowError("filter 的 into 必须是变量名")
    if config.get("into") in {config.get("list"), config.get("item")}:
        raise WorkflowError("filter 的 into 不能和 list 或 item 同名")
    maximum = config.get("max")
    if isinstance(maximum, bool) or not isinstance(maximum, int) or not 1 <= maximum <= 20:
        raise WorkflowError("filter 的 max 必须是 1 到 20 的整数")
    expression = config.get("expression")
    if not isinstance(expression, str) or not expression.strip():
        raise WorkflowError("filter 需要 expression")
    try:
        Parser(expression).parse()
    except ExprError as exc:
        raise WorkflowError(str(exc)) from exc


def _check_vars(config: dict) -> None:
    """写入或删除一个上下文变量。不执行代码，也不从别的变量复制。"""
    action = config.get("action")
    if action not in {"set", "unset"}:
        raise WorkflowError("vars 的 action 只能是 set 或 unset")
    if not _identifier(config.get("key")):
        raise WorkflowError("vars 的 key 必须是变量名")
    if action == "set" and "value" not in config:
        raise WorkflowError("vars 的 set 需要 value")
    if action == "unset" and "value" in config:
        raise WorkflowError("vars 的 unset 不能带 value")


def _check_merge(config: dict) -> None:
    """把映射里的标识符键写进上下文。不执行值，也不读取别的变量。"""
    if not _identifier(config.get("from")):
        raise WorkflowError("merge 的 from 必须是变量名")


def _check_throttle(config: dict) -> None:
    """只把列表的前 max 项写入 into。多出来的丢掉，这次运行不因此失败。"""
    if not _identifier(config.get("list")):
        raise WorkflowError("throttle 的 list 必须是变量名")
    if not _identifier(config.get("into")):
        raise WorkflowError("throttle 的 into 必须是变量名")
    if config.get("into") == config.get("list"):
        raise WorkflowError("throttle 的 into 不能和 list 同名")
    maximum = config.get("max")
    if isinstance(maximum, bool) or not isinstance(maximum, int) or not 1 <= maximum <= 20:
        raise WorkflowError("throttle 的 max 必须是 1 到 20 的整数")


def _check_choice(config: dict) -> None:
    """从列表取出一项写入 into。给出 index 时用它，省略时随机。不执行取出的值。"""
    if not _identifier(config.get("list")):
        raise WorkflowError("choice 的 list 必须是变量名")
    if not _identifier(config.get("into")):
        raise WorkflowError("choice 的 into 必须是变量名")
    if config.get("into") == config.get("list"):
        raise WorkflowError("choice 的 into 不能和 list 同名")
    if "index" not in config or config.get("index") is None:
        return
    index = config.get("index")
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise WorkflowError("choice 的 index 必须是非负整数")


def _check_coalesce(config: dict) -> None:
    """按 from 的顺序取第一个不是 None 的变量。缺失的名字跳过，不执行值。"""
    names = config.get("from")
    if not isinstance(names, list) or not 1 <= len(names) <= 10:
        raise WorkflowError("coalesce 的 from 必须是 1 到 10 个变量名")
    if any(not _identifier(name) for name in names):
        raise WorkflowError("coalesce 的 from 必须是变量名")
    if len(names) != len(set(names)):
        raise WorkflowError("coalesce 的 from 不能重复")
    if not _identifier(config.get("into")):
        raise WorkflowError("coalesce 的 into 必须是变量名")
    if config.get("into") in set(names):
        raise WorkflowError("coalesce 的 into 不能和 from 同名")


def _check_pass(config: dict) -> None:
    """什么都不做。note 如果写了，只当文字记下，不执行。"""
    if "note" not in config or config.get("note") is None:
        return
    note = config.get("note")
    if not isinstance(note, str) or any(char in note for char in "\r\n") or len(note) > 80:
        raise WorkflowError("pass 的 note 必须是一行不超过 80 个字符的文字")


def _check_trace(config: dict) -> None:
    """把一行说明记到运行轨迹。不改上下文，也不执行这段文字。"""
    message = config.get("message")
    if not isinstance(message, str) or not message.strip() or any(char in message for char in "\r\n") or len(message) > 200:
        raise WorkflowError("trace 的 message 必须是一行不超过 200 个字符的非空文字")


def _check_debounce(config: dict) -> None:
    """去掉列表里紧挨着的相同项。不执行这些值，也不改原来的列表。"""
    if not _identifier(config.get("list")):
        raise WorkflowError("debounce 的 list 必须是变量名")
    if not _identifier(config.get("into")):
        raise WorkflowError("debounce 的 into 必须是变量名")
    if config.get("into") == config.get("list"):
        raise WorkflowError("debounce 的 into 不能和 list 同名")


def _check_clamp(config: dict) -> None:
    """把整数收进 min 和 max。不执行表达式，布尔值不算整数。"""
    if not _identifier(config.get("from")):
        raise WorkflowError("clamp 的 from 必须是变量名")
    if not _identifier(config.get("into")):
        raise WorkflowError("clamp 的 into 必须是变量名")
    if config.get("into") == config.get("from"):
        raise WorkflowError("clamp 的 into 不能和 from 同名")
    low = config.get("min")
    high = config.get("max")
    if isinstance(low, bool) or not isinstance(low, int):
        raise WorkflowError("clamp 的 min 必须是整数")
    if isinstance(high, bool) or not isinstance(high, int):
        raise WorkflowError("clamp 的 max 必须是整数")
    if low > high:
        raise WorkflowError("clamp 的 min 不能大于 max")


def _check_length(config: dict) -> None:
    """把列表长度写成整数。不执行列表里的值，也不改原来的列表。"""
    if not _identifier(config.get("list")):
        raise WorkflowError("length 的 list 必须是变量名")
    if not _identifier(config.get("into")):
        raise WorkflowError("length 的 into 必须是变量名")
    if config.get("into") == config.get("list"):
        raise WorkflowError("length 的 into 不能和 list 同名")


def _check_emit(config: dict) -> None:
    """把一行说明追加到列表变量。不执行这段文字。"""
    if not _identifier(config.get("into")):
        raise WorkflowError("emit 的 into 必须是变量名")
    message = config.get("message")
    if not isinstance(message, str) or not message.strip() or any(char in message for char in "\r\n"):
        raise WorkflowError("emit 的 message 必须是非空字符串")


def _check_try(config: dict) -> None:
    """表达式失败时记到 error，并走 error 边，不让这次运行失败。"""
    expression = config.get("expression")
    if not isinstance(expression, str) or not expression.strip():
        raise WorkflowError("try 需要 expression")
    try:
        Parser(expression).parse()
    except ExprError as exc:
        raise WorkflowError(str(exc)) from exc
    error_name = config.get("error")
    into_name = config.get("into")
    if error_name is not None and not _identifier(error_name):
        raise WorkflowError("try 的 error 必须是变量名")
    if into_name is not None and not _identifier(into_name):
        raise WorkflowError("try 的 into 必须是变量名")
    if error_name is not None and error_name == into_name:
        raise WorkflowError("try 的 error 不能和 into 同名")


def _try_label(when):
    """try 的 when 只能是 ok、error，或省略表示默认边。"""
    if when is None:
        return None
    if isinstance(when, str) and when.strip() in {"ok", "error"}:
        return when.strip()
    raise WorkflowError("try 的 when 只能是 ok、error 或省略")


def _check_assert(config: dict) -> None:
    """断言使用同一套表达式。不成立时这次运行直接失败，不进入重试。"""
    expression = config.get("expression")
    if not isinstance(expression, str) or not expression.strip():
        raise WorkflowError("assert 需要 expression")
    try:
        Parser(expression).parse()
    except ExprError as exc:
        raise WorkflowError(str(exc)) from exc
    message = config.get("message")
    if message is None:
        return
    if not isinstance(message, str) or not message.strip() or any(char in message for char in "\r\n"):
        raise WorkflowError("assert 的 message 必须是非空字符串")


def _same_value(left, right) -> bool:
    """True 和 1 不算相同。只比较类型和值，不执行。"""
    return type(left) is type(right) and left == right


def _put_back(context: dict, key: str, previous) -> None:
    if previous is _MISSING:
        context.pop(key, None)
    else:
        context[key] = previous


def _switch_label(when):
    """switch 的 when 是匹配值。省略表示默认边。布尔留给 condition。"""
    if when is None:
        return None
    if isinstance(when, bool):
        raise WorkflowError("switch 的 when 要写成匹配值，不能用布尔")
    if isinstance(when, (int, float)):
        if isinstance(when, float) and not when.is_integer():
            return str(when)
        return str(int(when))
    if isinstance(when, str) and when.strip():
        return when.strip()
    raise WorkflowError("switch 的 when 必须是非空字符串或省略")


def _case_key(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not value.is_integer():
            return str(value)
        return str(int(value))
    if isinstance(value, str):
        return value
    raise WorkflowError("switch 的结果必须是字符串、数字或布尔")


def _switch_branch(matched, edges):
    if any(edge.get("when") == matched for edge in edges):
        return matched
    return None


_URL_VAR = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")


def fill_http_url(url: str, context: dict) -> str:
    """只替换已经存在的字符串变量。替换后再做公网地址检查。"""

    def replace(match: re.Match) -> str:
        value = context.get(match.group(1))
        if not isinstance(value, str) or not value:
            raise WorkflowError("HTTP 地址里的变量必须是已有的非空字符串")
        return value

    return _URL_VAR.sub(replace, url)


def assert_public_url(url: str, resolver) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise SecurityError("HTTP 节点只允许 http 或 https")
    host = parsed.hostname
    try:
        addresses = resolver(host)
    except OSError as exc:
        raise SecurityError("无法确认目标地址，已拒绝请求") from exc
    if not addresses:
        raise SecurityError("目标没有地址，已拒绝请求")
    for raw in addresses:
        addr = ipaddress.ip_address(raw)
        if any(
            (
                addr.is_private,
                addr.is_loopback,
                addr.is_link_local,
                addr.is_multicast,
                addr.is_reserved,
                addr.is_unspecified,
            )
        ):
            raise SecurityError("HTTP 节点拒绝访问内网、本机和链路本地地址")


def _context_size(context: dict) -> None:
    if len(json.dumps(context, ensure_ascii=False).encode("utf-8")) > MAX_CONTEXT_BYTES:
        raise WorkflowError("上下文超过 16384 字节")


def dry_run(workflow: dict) -> dict:
    """只给出依赖顺序。不调用 HTTP、模型、Shell，也不读取审批结果。"""
    validate(workflow)
    nodes = {node["id"]: node for node in workflow["nodes"]}
    incoming = {node_id: 0 for node_id in nodes}
    outgoing = defaultdict(list)
    for edge in workflow.get("edges") or []:
        outgoing[edge["from"]].append(edge["to"])
        incoming[edge["to"]] += 1
    start = next(node["id"] for node in workflow["nodes"] if node["type"] == "start")
    ready = sorted((node_id for node_id, count in incoming.items() if count == 0), key=lambda item: (item != start, item))
    order = []
    while ready:
        node_id = ready.pop(0)
        order.append(node_id)
        for nxt in outgoing[node_id]:
            incoming[nxt] -= 1
            if incoming[nxt] == 0:
                ready.append(nxt)
    return {
        "name": workflow["name"],
        "order": order,
        "steps": [{"id": node_id, "type": nodes[node_id]["type"]} for node_id in order],
        "node_count": len(nodes),
        "executed": False,
        "network": False,
        "shell_executed": False,
    }


def execute(workflow: dict, inputs: dict | None = None, transport=None, resolver=None, approvals=None, prior=None, provider=None) -> dict:
    validate(workflow)
    context = dict(inputs or {})
    for item in workflow.get("inputs") or []:
        if item.get("required") and item["name"] not in context:
            raise WorkflowError(f"缺少必填输入 {item['name']}")
    _context_size(context)
    nodes = {node["id"]: node for node in workflow["nodes"]}
    outgoing = defaultdict(list)
    incoming = defaultdict(list)
    for edge in workflow.get("edges") or []:
        outgoing[edge["from"]].append(edge)
        incoming[edge["to"]].append(edge)
    start = next(node["id"] for node in workflow["nodes"] if node["type"] == "start")
    # Ordered membership keeps simultaneously ready siblings in activation (edge) order.
    activated = {start: None}
    completed = set()
    states = {node_id: "pending" for node_id in nodes}
    logs = []
    attempts = {node_id: 0 for node_id in nodes}
    paused_at = None
    steps = 0
    approvals = dict(approvals or {})
    for node_id, output in (prior or {}).items():
        if node_id not in nodes:
            raise WorkflowError("恢复记录里有未知节点")
        states[node_id] = "succeeded"
        completed.add(node_id)
        activated[node_id] = None
        _restore_context(nodes[node_id], output if isinstance(output, dict) else {}, context)
        _activate(nodes[node_id], output, outgoing[node_id], activated)

    while True:
        steps += 1
        if steps > 200:
            raise WorkflowError("执行步数超过上限")
        ready = []
        for node_id in activated:
            if node_id in completed:
                continue
            preds = [edge["from"] for edge in incoming[node_id] if edge["from"] in activated]
            if all(pred in completed for pred in preds):
                ready.append(node_id)
        if not ready:
            break
        for node_id in ready:
            node = nodes[node_id]
            config = node.get("config") or {}
            retry = int((config.get("retry") or {}).get("max") or 0)
            try:
                output = _run_node(node, context, transport, resolver, approvals, provider)
                if node["type"] in {"switch", "try"}:
                    output["branch"] = _switch_branch(output.get("matched"), outgoing[node_id])
                if node["type"] == "join":
                    arrived = [edge["from"] for edge in incoming[node_id] if edge["from"] in completed]
                    output = {"arrived": arrived, "count": len(arrived)}
                attempts[node_id] += 1
                states[node_id] = "succeeded"
                completed.add(node_id)
                logs.append({"node": node_id, "status": "succeeded", "output": output})
                _activate(node, output, outgoing[node_id], activated)
            except NodeFailed as exc:
                attempts[node_id] += 1
                logs.append({"node": node_id, "status": "retry", "message": str(exc), "attempt": attempts[node_id]})
                if attempts[node_id] <= retry:
                    continue
                states[node_id] = "failed"
                return _result(workflow, "failed", states, logs, context, attempts, str(exc))
            except SecurityError as exc:
                states[node_id] = "failed"
                logs.append({"node": node_id, "status": "blocked", "message": str(exc)})
                return _result(workflow, "failed", states, logs, context, attempts, str(exc))
            except WorkflowError as exc:
                if str(exc).startswith("等待审批:"):
                    paused_at = node_id
                    states[node_id] = "paused"
                    logs.append({"node": node_id, "status": "paused"})
                    return _result(workflow, "paused", states, logs, context, attempts, None, paused_at)
                states[node_id] = "failed"
                logs.append({"node": node_id, "status": "failed", "message": str(exc)})
                return _result(workflow, "failed", states, logs, context, attempts, str(exc))
    for node_id, state in states.items():
        if state == "pending":
            states[node_id] = "skipped"
    status = "succeeded" if any(nodes[node_id]["type"] == "end" and states[node_id] == "succeeded" for node_id in states) else "failed"
    return _result(workflow, status, states, logs, context, attempts, None if status == "succeeded" else "没有到达 end")


def _restore_context(node, output, context) -> None:
    kind = node["type"]
    config = node.get("config") or {}
    if kind == "script" and config.get("action") == "set":
        key = config.get("key") or ""
        if isinstance(key, str) and key.isidentifier():
            source = config.get("from")
            if isinstance(source, str) and source.isidentifier() and source in context:
                context[key] = context[source]
            else:
                context[key] = config.get("value")
            _context_size(context)
        return
    if kind == "vars":
        key = config.get("key") or ""
        if isinstance(key, str) and key.isidentifier():
            if config.get("action") == "set":
                context[key] = config.get("value")
                _context_size(context)
            elif config.get("action") == "unset":
                context.pop(key, None)
        return
    if kind == "try":
        if not output.get("caught"):
            error_name = config.get("error")
            if isinstance(error_name, str) and error_name.isidentifier():
                context.pop(error_name, None)
        written = output.get("context")
        if isinstance(written, dict):
            for key, value in written.items():
                if isinstance(key, str) and key.isidentifier():
                    context[key] = value
            _context_size(context)
        return
    if kind in {"http", "foreach", "map", "filter", "merge", "throttle", "choice", "coalesce", "emit", "debounce", "clamp", "length"}:
        written = output.get("context")
        if isinstance(written, dict):
            for key, value in written.items():
                if isinstance(key, str) and key.isidentifier():
                    context[key] = value
            _context_size(context)


def _activate(node, output, edges, activated) -> None:
    if node["type"] in {"switch", "try"}:
        branch = output.get("branch")
        for edge in edges:
            when = edge.get("when")
            if branch is None:
                if when is None:
                    activated[edge["to"]] = None
            elif when == branch:
                activated[edge["to"]] = None
        return
    if node["type"] == "condition":
        value = bool(output.get("value"))
        for edge in edges:
            when = edge.get("when")
            if when is None or (when == "true" and value) or (when == "false" and not value):
                activated[edge["to"]] = None
        return
    for edge in edges:
        activated[edge["to"]] = None


def _run_node(node, context, transport, resolver, approvals, provider=None):
    kind = node["type"]
    config = node.get("config") or {}
    timeout = float(config.get("timeout_seconds", 30))
    if kind == "start":
        return {"started": True}
    if kind == "end":
        return {"finished": True}
    if kind == "join":
        return {"joined": True}
    if kind == "delay":
        seconds = float(config.get("seconds") or 0)
        if seconds < 0:
            raise WorkflowError("等待时间不能为负")
        if seconds > timeout:
            raise WorkflowError("节点超时")
        return {"delayed": seconds}
    if kind == "condition":
        try:
            value = bool(evaluate(config.get("expression") or "false", context))
        except ExprError as exc:
            raise WorkflowError(str(exc)) from exc
        return {"value": value}
    if kind == "assert":
        try:
            value = evaluate(config.get("expression") or "false", context)
        except ExprError as exc:
            raise WorkflowError(str(exc)) from exc
        if not value:
            message = config.get("message")
            if isinstance(message, str) and message.strip():
                raise WorkflowError(f"断言失败: {message.strip()}")
            raise WorkflowError("断言失败")
        return {"asserted": True}
    if kind == "try":
        error_name = config.get("error")
        into_name = config.get("into")
        try:
            value = evaluate(config.get("expression") or "false", context)
        except ExprError as exc:
            written = {}
            if isinstance(error_name, str):
                context[error_name] = str(exc)
                written[error_name] = context[error_name]
                _context_size(context)
            return {"caught": True, "matched": "error", "context": written}
        if isinstance(error_name, str):
            context.pop(error_name, None)
        written = {}
        if isinstance(into_name, str):
            context[into_name] = value
            written[into_name] = value
            _context_size(context)
        return {"caught": False, "matched": "ok", "context": written}
    if kind == "switch":
        try:
            value = evaluate(config.get("expression") or "false", context)
        except ExprError as exc:
            raise WorkflowError(str(exc)) from exc
        return {"value": value, "matched": _case_key(value)}
    if kind == "foreach":
        list_name = config.get("list")
        item_name = config.get("item")
        if list_name not in context:
            raise WorkflowError(f"上下文没有变量 {list_name}")
        items = context[list_name]
        if not isinstance(items, list):
            raise WorkflowError("foreach 的 list 必须是列表")
        maximum = config.get("max")
        if isinstance(maximum, bool) or not isinstance(maximum, int) or len(items) > maximum:
            raise WorkflowError("foreach 超过最大次数")
        expression = config.get("expression")
        break_expr = config.get("break")
        previous = context[item_name] if item_name in context else _MISSING
        collected = []
        stopped = False
        try:
            for value in items:
                context[item_name] = value
                if isinstance(break_expr, str):
                    try:
                        if evaluate(break_expr, context):
                            stopped = True
                            break
                    except ExprError as exc:
                        raise WorkflowError(str(exc)) from exc
                if isinstance(expression, str):
                    try:
                        collected.append(evaluate(expression, context))
                    except ExprError as exc:
                        raise WorkflowError(str(exc)) from exc
                else:
                    collected.append(value)
        except WorkflowError:
            _put_back(context, item_name, previous)
            raise
        written = {}
        if items:
            written[item_name] = context[item_name]
        else:
            _put_back(context, item_name, previous)
        into_name = config.get("into")
        if isinstance(into_name, str):
            context[into_name] = collected
            written[into_name] = collected
        _context_size(context)
        output = {"count": len(collected), "context": written}
        if isinstance(break_expr, str):
            output["stopped"] = stopped
        return output
    if kind == "map":
        list_name = config.get("list")
        item_name = config.get("item")
        into_name = config.get("into")
        if list_name not in context:
            raise WorkflowError(f"上下文没有变量 {list_name}")
        items = context[list_name]
        if not isinstance(items, list):
            raise WorkflowError("map 的 list 必须是列表")
        maximum = config.get("max")
        if isinstance(maximum, bool) or not isinstance(maximum, int) or len(items) > maximum:
            raise WorkflowError("map 超过最大次数")
        expression = config.get("expression")
        previous = context[item_name] if item_name in context else _MISSING
        collected = []
        try:
            for value in items:
                context[item_name] = value
                try:
                    collected.append(evaluate(expression, context))
                except ExprError as exc:
                    raise WorkflowError(str(exc)) from exc
        except WorkflowError:
            _put_back(context, item_name, previous)
            raise
        _put_back(context, item_name, previous)
        context[into_name] = collected
        _context_size(context)
        return {"count": len(collected), "context": {into_name: collected}}
    if kind == "filter":
        list_name = config.get("list")
        item_name = config.get("item")
        into_name = config.get("into")
        if list_name not in context:
            raise WorkflowError(f"上下文没有变量 {list_name}")
        items = context[list_name]
        if not isinstance(items, list):
            raise WorkflowError("filter 的 list 必须是列表")
        maximum = config.get("max")
        if isinstance(maximum, bool) or not isinstance(maximum, int) or len(items) > maximum:
            raise WorkflowError("filter 超过最大次数")
        expression = config.get("expression")
        previous = context[item_name] if item_name in context else _MISSING
        kept = []
        try:
            for value in items:
                context[item_name] = value
                try:
                    if evaluate(expression, context):
                        kept.append(value)
                except ExprError as exc:
                    raise WorkflowError(str(exc)) from exc
        except WorkflowError:
            _put_back(context, item_name, previous)
            raise
        _put_back(context, item_name, previous)
        context[into_name] = kept
        _context_size(context)
        return {"count": len(kept), "context": {into_name: kept}}
    if kind == "vars":
        action = config.get("action")
        key = config.get("key") or ""
        if not isinstance(key, str) or not key.isidentifier():
            raise SecurityError("变量名不合法")
        if action == "set":
            context[key] = config.get("value")
            _context_size(context)
            return {"set": key}
        if action == "unset":
            removed = key in context
            context.pop(key, None)
            return {"unset": key, "removed": removed}
        raise SecurityError("vars 的 action 只能是 set 或 unset")
    if kind == "merge":
        source_name = config.get("from") or ""
        if not isinstance(source_name, str) or not source_name.isidentifier():
            raise WorkflowError("merge 的 from 必须是变量名")
        if source_name not in context:
            raise WorkflowError(f"上下文没有变量 {source_name}")
        source = context[source_name]
        if not isinstance(source, dict):
            raise WorkflowError("merge 的 from 必须是映射")
        written = {}
        for key, value in source.items():
            if isinstance(key, str) and key.isidentifier():
                context[key] = value
                written[key] = value
        _context_size(context)
        return {"merged": list(written), "count": len(written), "context": written}
    if kind == "throttle":
        list_name = config.get("list")
        into_name = config.get("into")
        if list_name not in context:
            raise WorkflowError(f"上下文没有变量 {list_name}")
        items = context[list_name]
        if not isinstance(items, list):
            raise WorkflowError("throttle 的 list 必须是列表")
        maximum = config.get("max")
        if isinstance(maximum, bool) or not isinstance(maximum, int) or not 1 <= maximum <= 20:
            raise WorkflowError("throttle 的 max 必须是 1 到 20 的整数")
        kept = list(items[:maximum])
        context[into_name] = kept
        _context_size(context)
        return {"kept": len(kept), "dropped": len(items) - len(kept), "context": {into_name: kept}}
    if kind == "choice":
        list_name = config.get("list")
        into_name = config.get("into")
        if list_name not in context:
            raise WorkflowError(f"上下文没有变量 {list_name}")
        items = context[list_name]
        if not isinstance(items, list):
            raise WorkflowError("choice 的 list 必须是列表")
        if not items:
            raise WorkflowError("choice 的 list 不能为空")
        index = config.get("index")
        if index is None:
            index = random.randrange(len(items))
        elif isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise WorkflowError("choice 的 index 必须是非负整数")
        if index >= len(items):
            raise WorkflowError("choice 的 index 超出列表")
        chosen = items[index]
        context[into_name] = chosen
        _context_size(context)
        return {"index": index, "context": {into_name: chosen}}
    if kind == "coalesce":
        names = config.get("from")
        into_name = config.get("into")
        if not isinstance(names, list):
            raise WorkflowError("coalesce 的 from 必须是 1 到 10 个变量名")
        chosen_name = None
        chosen = None
        for name in names:
            if isinstance(name, str) and name in context and context[name] is not None:
                chosen_name = name
                chosen = context[name]
                break
        context[into_name] = chosen
        _context_size(context)
        return {"found": chosen_name is not None, "from": chosen_name, "context": {into_name: chosen}}
    if kind == "emit":
        into_name = config.get("into")
        message = config.get("message")
        if not isinstance(message, str) or not message.strip():
            raise WorkflowError("emit 的 message 必须是非空字符串")
        if into_name in context:
            current = context[into_name]
            if not isinstance(current, list):
                raise WorkflowError("emit 的 into 必须是列表")
            log = list(current)
        else:
            log = []
        log.append(message)
        context[into_name] = log
        _context_size(context)
        return {"emitted": message, "count": len(log), "context": {into_name: log}}
    if kind == "pass":
        note = config.get("note")
        if note is None or (isinstance(note, str) and not note.strip()):
            return {"passed": True}
        if not isinstance(note, str) or any(char in note for char in "\r\n") or len(note) > 80:
            raise WorkflowError("pass 的 note 必须是一行不超过 80 个字符的文字")
        return {"passed": True, "note": note}
    if kind == "trace":
        message = config.get("message")
        if not isinstance(message, str) or not message.strip() or any(char in message for char in "\r\n") or len(message) > 200:
            raise WorkflowError("trace 的 message 必须是一行不超过 200 个字符的非空文字")
        return {"traced": message}
    if kind == "debounce":
        list_name = config.get("list")
        into_name = config.get("into")
        if list_name not in context:
            raise WorkflowError(f"上下文没有变量 {list_name}")
        items = context[list_name]
        if not isinstance(items, list):
            raise WorkflowError("debounce 的 list 必须是列表")
        kept = []
        for value in items:
            if kept and _same_value(kept[-1], value):
                continue
            kept.append(value)
        context[into_name] = kept
        _context_size(context)
        return {"kept": len(kept), "dropped": len(items) - len(kept), "context": {into_name: kept}}
    if kind == "clamp":
        source_name = config.get("from")
        into_name = config.get("into")
        if source_name not in context:
            raise WorkflowError(f"上下文没有变量 {source_name}")
        value = context[source_name]
        if isinstance(value, bool) or not isinstance(value, int):
            raise WorkflowError("clamp 的值必须是整数")
        low = config.get("min")
        high = config.get("max")
        clamped = min(max(value, low), high)
        context[into_name] = clamped
        _context_size(context)
        return {"clamped": clamped, "context": {into_name: clamped}}
    if kind == "length":
        list_name = config.get("list")
        into_name = config.get("into")
        if list_name not in context:
            raise WorkflowError(f"上下文没有变量 {list_name}")
        items = context[list_name]
        if not isinstance(items, list):
            raise WorkflowError("length 的 list 必须是列表")
        size = len(items)
        context[into_name] = size
        _context_size(context)
        return {"length": size, "context": {into_name: size}}
    if kind == "script":
        if config.get("action") != "set":
            raise SecurityError("script 节点只允许 action: set，不执行任意代码")
        key = config.get("key") or ""
        if not key.isidentifier():
            raise SecurityError("变量名不合法")
        source = config.get("from")
        if source is not None:
            if not isinstance(source, str) or not source.isidentifier() or source not in context:
                raise SecurityError("script 的 from 必须是已有变量")
            context[key] = context[source]
        else:
            context[key] = config.get("value")
        _context_size(context)
        return {"set": key}
    if kind == "shell":
        return {"executed": False, "status": "pending_approval"}
    if kind == "approval":
        decision = approvals.get(node["id"])
        if isinstance(decision, dict):
            if decision.get("approved") is True:
                return {"approved": True, "by": str(decision.get("by") or "")}
            if decision.get("approved") is False:
                raise NodeFailed("审批被拒绝")
        if decision is True:
            return {"approved": True, "by": ""}
        if decision is False:
            raise NodeFailed("审批被拒绝")
        raise WorkflowError(f"等待审批:{node['id']}")
    if kind == "agent":
        if provider is None:
            raise WorkflowError("没有配置模型提供方，已拒绝发送请求")
        prompt = str(config.get("prompt") or "")
        return {"text": provider.complete(prompt)}
    if kind == "http":
        url = fill_http_url(str(config.get("url") or ""), context)
        assert_public_url(url, resolver or _default_resolver)
        if transport is None:
            raise WorkflowError("没有配置 HTTP 传输，拒绝直接访问网络")
        result = transport(config.get("method") or "GET", url, timeout)
        written = {}
        if isinstance(result, dict):
            for key, value in result.items():
                if isinstance(key, str) and key.isidentifier():
                    context[key] = value
                    written[key] = value
            _context_size(context)
        return {"called": True, "context": written}
    raise WorkflowError(f"未实现的节点 {kind}")


def _default_resolver(host: str):
    import socket

    return [item[4][0] for item in socket.getaddrinfo(host, None)]


def _redact_text(text: str) -> str:
    text = re.sub(r"ghp_[A-Za-z0-9]{20,}", "[REDACTED_TOKEN]", text)
    text = re.sub(r"github_pat_[A-Za-z0-9_]+", "[REDACTED_TOKEN]", text)
    return text


def _redact_value(value):
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_value(item) for key, item in value.items()}
    return value


def _result(workflow, status, states, logs, context, attempts, error, paused_at=None) -> dict:
    safe_logs = _redact_value(logs)
    traced = []
    for item in safe_logs:
        output = item.get("output") if isinstance(item, dict) else None
        if isinstance(output, dict) and isinstance(output.get("traced"), str):
            traced.append(output["traced"])
    result = {
        "name": workflow["name"],
        "status": status,
        "states": states,
        "logs": safe_logs,
        "context": _redact_value(context),
        "attempts": attempts,
        "error": error,
        "paused_at": paused_at,
        "shell_executed": False,
    }
    if traced:
        result["trace"] = traced
    return result
