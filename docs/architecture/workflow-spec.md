# 工作流定义 1

```yaml
name: 名称
version: 1
nodes:
  - id: start
    type: start
  - id: gate
    type: condition
    config:
      expression: "status == 'ok'"
      timeout_seconds: 30
  - id: done
    type: end
edges:
  - from: start
    to: gate
  - from: gate
    to: done
    when: "true"
```

可选的 `inputs` 是列表。每一项要有合法标识符 `name`。`required: true` 的输入在执行前必须出现；空跑只检查定义，不要求已经赋值。

节点类型：`start`、`end`、`condition`、`switch`、`foreach`、`map`、`filter`、`assert`、`vars`、`try`、`join`、`merge`、`throttle`、`choice`、`coalesce`、`emit`、`script`、`http`、`delay`、`approval`、`shell`、`agent`。

`switch.config.expression` 使用同一套表达式。结果会转成字符串：布尔变成 `true` 或 `false`，整数值的数字去掉小数。从 switch 出发的边用 `when` 写出要匹配的值；省略 `when` 的边是默认边，每个 switch 最多一条。匹配到的边会执行，其余后继保持跳过。`when: true` 这种布尔值不能用于 switch。

`foreach` 读取 `list` 指向的列表变量。`item` 是每一项的变量名，`max` 是 1 到 20 的整数。列表比 `max` 长时，这次运行失败，并且不写入结果。可选的 `expression` 用同一套表达式对每一项求值；省略时结果就是列表项本身。`into` 收到按顺序收集的结果。循环只在这个节点内部进行，后面的节点仍只执行一次。空跑不遍历列表。

`map` 读取 `list` 指向的列表变量。`item` 只在节点内部使用，结束后恢复成原来的值，没有原值时从上下文去掉。`expression` 必填，用同一套表达式对每一项求值。`into` 收到按顺序收集的结果。`max` 是 1 到 20 的整数。列表比 `max` 长，或表达式失败时，这次运行失败，并且不写入 `into`。后面的节点仍只执行一次。空跑不遍历列表。

`filter` 读取 `list` 指向的列表变量。`item` 只在节点内部使用，结束后恢复成原来的值，没有原值时从上下文去掉。`expression` 必填。结果为真的项按原顺序写入 `into`，结果为假的项丢掉。`max` 是 1 到 20 的整数。列表比 `max` 长，或表达式失败时，这次运行失败，并且不写入 `into`。后面的节点仍只执行一次。空跑不遍历列表。

`assert.config.expression` 使用同一套表达式。结果为真时节点成功，不改上下文。结果为假时这次运行直接失败，不消耗 `retry`，后面的节点不执行。可选的 `message` 是一行非空说明，会写进错误信息。空跑不计算表达式。

`vars.config.action` 只能是 `set` 或 `unset`，并提供合法的 `key`。`set` 必须带 `value`，原样写入上下文。`unset` 不能带 `value`；变量不存在时节点仍然成功。空跑不改上下文。

`try.config.expression` 使用同一套表达式。成功时可选的 `into` 收到结果，并去掉 `error` 变量；边的 `when: ok` 会执行。表达式无法计算时，可选的 `error` 收到说明，边的 `when: error` 会执行，这次运行不因此失败，也不消耗 `retry`。`ok` 和 `error` 各自最多一条，省略 `when` 的默认边最多一条。未选中的分支不执行。空跑不计算表达式。

`join` 至少有两条入边。调度会等已经启动的前驱都成功后才执行它。成功时输出 `arrived` 是这些前驱的 id，`count` 是个数。前驱失败时 join 不会执行。它不另开线程。空跑只把 join 排在它的前驱后面。

`merge` 读取 `from` 指向的映射变量。键是合法标识符时，把对应的值原样写进上下文，同名变量会被覆盖，嵌套映射不会再拆开。不是标识符的键会跳过。变量不存在，或它不是映射时，这次运行失败，并且不写入这些键。它不执行值里的文本。空跑不读取上下文。

`throttle` 读取 `list` 指向的列表，把前 `max` 项原样写入 `into`。`max` 是 1 到 20 的整数。列表更长时，多出来的项不写入，这次运行仍然成功。列表不存在，或它不是列表时，这次运行失败，并且不写入 `into`。它不执行列表里的文本。空跑不读取上下文。

`choice` 读取 `list` 指向的列表，把一项原样写入 `into`。`index` 是从 0 开始的下标；省略时在这次运行里随机选一项。下标超出列表、列表为空、变量不存在或不是列表时，这次运行失败，并且不写入 `into`。它不执行取出的值。空跑不读取上下文。

`coalesce` 的 `from` 是 1 到 10 个不重复的变量名。按这个顺序取第一个存在且不是 None 的值，原样写入 `into`。不存在的名字跳过。`0`、`false` 和空字符串会保留。全都没有时写入 None，这次运行仍然成功。它不执行这些值。空跑不读取上下文。

`emit` 把 `message` 原样追加到 `into`。`message` 是一行非空文字。`into` 不存在时新建列表。`into` 已存在但不是列表时，这次运行失败，并且不改原来的值。它不执行这段文字。空跑不读取上下文。

`script.config.action` 只能是 `set`，并提供合法的 `key`。`http.config.url` 必须是 http 或 https，目标地址不能是内网。`shell` 不执行 `command`。`delay` 的 `seconds` 大于 `timeout_seconds` 时失败。`retry.max` 是额外重试次数，最大 5。

边的 `when` 只能省略、`true` 或 `false`。条件节点按表达式结果选择边。节点 id 不要使用 YAML 会当成布尔值的 `yes`、`no`、`on`、`off`。
