# AI Workflow Hub

工作流负责顺序、分支、重试和审批。节点只做一件受限的事。当前版本不绑定模型厂商，也没有可视化编辑器。

## 0.1.0 能做什么

- 解析并校验 version 1 的 YAML：唯一的 start、至少一个 end、无环、节点不超过 100 个。
- 运行 start、end、condition、script、http、delay、approval 和 shell。
- condition 使用自写表达式，只支持比较、与或非和括号，不调用 `eval`。
- switch 用同一个表达式算出字符串、数字或布尔，再选择 when 与之相等的边。没有相等的边时，只走省略 when 的默认边。未选中的分支不执行。
- foreach 遍历一个列表变量，把每一项的结果写入 `into`。`max` 是 1 到 20，列表更长时这次运行失败。后面的节点不会按项重复执行。
- assert 用同一个表达式做检查。结果为假时这次运行直接失败，不进入重试，后续节点不执行。
- map 用同一个表达式把列表逐项写成 `into`。`max` 是 1 到 20，列表更长或表达式失败时不写入结果。循环变量在节点结束后恢复原值，后面的节点只执行一次。
- vars 的 `set` 把字面量写进上下文，`unset` 删除这个变量。变量不存在时删除仍然成功。它不执行代码，也不从别的变量复制。
- try 用同一个表达式。计算失败时把说明写入 `error`，只走 `when: error`。成功时把结果写入 `into`，只走 `when: ok`。失败不进入重试，也不会让这次运行直接失败。
- join 至少有两条入边。已经启动的前驱都成功后才继续，并列出到达的前驱。它在同一进程里等待，不另开线程。
- merge 把 `from` 指向的映射写进上下文。只有合法标识符键会写入，同名变量会被覆盖。不是标识符的键会跳过。变量不存在或不是映射时这次运行失败，并且不写入这些键。值按原样保存，不执行。
- throttle 把列表的前 `max` 项写入 `into`。`max` 是 1 到 20。列表更长时丢掉后面的项，这次运行不因此失败。列表不存在或不是列表时不写入结果。它不执行表达式。
- choice 从列表取出一项写入 `into`。给出 `index` 时用这个下标，省略时随机选。下标越界或空列表时这次运行失败，并且不写入结果。取出的值不执行。
- coalesce 按 `from` 的顺序取第一个不是 None 的变量写入 `into`。缺失的名字会跳过。`0`、`false` 和空字符串会保留。全都没有时写入 None，这次运行仍然成功。它不执行这些值。
- emit 把一行 `message` 追加到 `into` 指向的列表。变量不存在时新建列表。变量不是列表时这次运行失败，并且不改原来的值。这段文字不执行。
- filter 用同一个表达式留下列表里结果为真的项，写入 `into`。`max` 是 1 到 20，列表更长或表达式失败时不写入结果。循环变量在节点结束后恢复原值，后面的节点只执行一次。
- script 只允许 `action: set`。可以用 `from` 复制一个已经存在的变量，不能执行代码。
- http 地址可以写 `{{变量}}`，只替换上下文里已有的非空字符串，替换后再拒绝本机、内网和链路本地地址。库函数默认没有传输器，因此不会自己发请求。
- shell 节点只记录“未执行”，不会启动进程。
- 重试最多 5 次。delay 超过 `timeout_seconds` 会失败。
- approval 会暂停。带上已成功节点的输出和审批结果后可以继续。

## 限制

- 恢复会跳过已成功节点，但没有独立的数据库持久化。
- join 只在同一进程里等待入边，不会把分支放到别的线程或机器上。没有图形编辑器。
- API 进程重启后，内存里的运行记录会消失。

工作流字段见 `docs/architecture/workflow-spec.md`。

## 本地运行

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
pytest
uvicorn workflow_hub.api:app --reload
```

## 许可证

Apache-2.0。

## 语言和 Spring AI

默认语言是中文。请求带 `Accept-Language: en` 或 `?lang=en` 时，错误信息和工具说明返回英文。源码、SQL、日志原文不翻译。

Spring AI 不内嵌在本服务里。把 `spring-ai/pom-snippet.xml` 的 `spring-ai-starter-mcp-client` 加到 Spring AI 应用，连接配置由 `spring-ai/application-mcp.yml` 指向 Nacos，地址写在 `nacos/spring-mcp.yaml`。端点默认是 `/mcp`。本仓库的测试覆盖 MCP 的 initialize、tools/list 和 tools/call，不编译 Java。

## 配置

服务地址不写进镜像。设置 `NACOS_SERVER` 后，进程启动时读取 Nacos 中的服务配置，默认 dataId 见 `nacos/service.properties`。没有 Nacos 时使用 `APP_HOST`、`APP_PORT`、`APP_DATABASE` 和 `APP_LOCALE`。

Spring AI 的 MCP 地址放在 Nacos 的 `nacos/spring-mcp.yaml`。`spring-ai/application-mcp.yml` 只指向 Nacos，不写服务地址。

## 镜像

```bash
docker build -t ai-workflow-hub:local .
```

`main` 分支的 `.github/workflows/image.yml` 会把镜像推到 `ghcr.io/wangcheng-coder/ai-workflow-hub`。

## 页面

打开服务根路径 `/`。五个项目使用同一套版式：顶栏、左右两栏、中英文切换。页面只调用本服务已有的接口。
