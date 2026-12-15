# nonebot-plugin-strategy-router

让 NoneBot2 在多轮对话中把消息交给合适的业务插件。业务用 `on_route()` 声明能力，Router 负责鉴权、选路和任务归属，命中的 Handler 接收入口的**原生消息**并决定怎么回复。模型不执行代码，也不代写业务答案。

默认 `prefer`。同一个销售插件既能“按城市拆分刚才的结果”，也能“另外分析一家公司的报表”。前者复用原任务，后者新建任务，不共享历史。等待报表时可以插问天气；随后发回报表，可恢复仍在有效期的销售任务。业务不需要自行解析换题命令。详见[追问、换题与恢复](docs/design.md#54-追问与换题流程)。

> **升级提示**：从 `v0.2.0` 起默认使用 `prefer`。一次性业务请显式声明 `affinity="none"`。需要保留切换前确认可配置 `STRATEGY_ROUTER_CONFIRM_SWITCH=true`。对话原文默认不随历史外发；经授权后设置 `STRATEGY_ROUTER_HISTORY_TURNS=3`，让分类器参考最近三轮，例如理解“那杭州呢”。[迁移说明](docs/operations.md#多轮路由升级)

**插件默认关闭。** 适合本地开发和受控试点。支持 Python 3.11–3.14；OpenAI Responses 和 TypeSafe Jev 均使用异步 HTTP，不依赖厂商 SDK、Agents SDK、Handoffs 或 As Tool。也可以只使用本地规则。

[离线示例](examples/README.md) · [业务与 Provider 接入](docs/integration.md) · [部署、迁移与恢复](docs/operations.md) · [架构与流程图](docs/design.md) · [配置模板](.env.example) · [更新记录](CHANGELOG.md)

运行日志使用 NoneBot 的 `logger`，搜索 `strategy-router` 可查看启动、选路、业务处理和投递结果。参见[排查日志](docs/operations.md#排查日志)。

## 在已有 NoneBot 项目中试用

想直接跑通自然消息、快捷命令和多轮文件补参？使用[完整示例](examples/README.md)，无需模型密钥。下文是另一种最小接入方式，二选一即可。

1. 在宿主的 Python 环境中安装 `v0.2.0`。示例使用 SQLite 和 OneBot V11；若宿主已有其他驱动，按需省略 extras。必须安装 Git，因为 [UniPerm](https://github.com/jhupo/nonebot-plugin-uniperm) 固定到 v0.2.0 的 Git 提交。

   ```shell
   python -m pip install "nonebot-plugin-strategy-router[sqlite,onebot] @ git+https://github.com/jhupo/nonebot-plugin-strategy-router.git@v0.2.0"
   ```

2. 在宿主插件列表加载 `nonebot_plugin_strategy_router` 和业务插件。Router 会 `require()` Alconna、Uninfo、ORM、`uniperm`。宿主负责注册适配器和配置数据库。建议先保持关闭，在宿主根目录按[迁移说明](docs/operations.md)执行 `nb orm upgrade` 和 `nb orm check`。

3. 把以下示例保存为宿主的业务插件，确保该插件在启动前被加载。

   ```python
   from nonebot import require
   from nonebot.adapters import Message
   from nonebot.params import EventMessage

   require("nonebot_plugin_strategy_router")
   from nonebot_plugin_strategy_router import on_route
   from uniperm import NodeSpec, declare

   declare(NodeSpec("demo.read", description="Read demo tasks"))
   demo = on_route("demo.echo", "Echo demo", permission_node="demo.read")

   @demo.handle()
   async def handle(message: Message = EventMessage()):
       await demo.finish(message)
   ```

   和 `on_message()` 一样，按需声明参数即可，不必返回路由结果。区别是 `on_route()` 不订阅全局消息，只有选中这条路由时才执行。`finish()` 结束本轮，回复由 Router 在复核权限和取消状态后投递。需要追问或保持任务时，再看[多轮示例](docs/integration.md#需要多轮任务时)。

4. 选择一个 Provider。只想离线试用时，在宿主可导入路径创建 `local_rules.py`：

   ```python
   from nonebot_plugin_strategy_router import Provider as BaseProvider, RouteDecision

   class Provider(BaseProvider):
       async def decide(self, *, state, options):
           for key, option in options.items():
               if option.description == "Echo demo" and "demo" in state.text:
                   return RouteDecision.matched(key)
           return RouteDecision.no_match()
   ```

   宿主 `.env` 中设置：

   ```dotenv
   STRATEGY_ROUTER_ENABLED=true
   STRATEGY_ROUTER_PROVIDER=local_rules
   ```

   也可以选用 `openai` 或 `jev`，配置见下方。只初始化所选实现，不跨供应商回退。

5. 重启宿主。通过 UniPerm 向测试主体分别授予 `router.use`、`demo.read`。在私聊或群内明确指向机器人，发送 `demo hello`，应只收到一次 `demo hello`。若没有响应，先检查 `/perm check router.use` 和 `/perm check demo.read`。

## 消息入口

`on_route()` 默认只注册自然语言能力。它接受 NoneBot 的 `rule`、`permission`、`handlers` 和 `state`。业务还可以显式传 `cmd=` 注册一条独立的 `on_command()` 快捷命令，复用同一处理器。命令不选路、不改变对话任务。见[注册参数与独立命令](docs/integration.md#注册参数与独立命令)。业务要读取身份时直接注入 UniPerm 的 `PermCtx`。

**直接发需求，不要加命令前缀。** 例如发“分析上周销售”，再发“按城市拆分”。一般换题直接发新需求即可。要排除旧任务，先发 `/route new`，收到提示后另发“杭州明天天气如何”。命令只管理任务，既不交给分类模型，也不交给当前绑定的业务。普通的 `cancel` 或“取消订单”不是管理命令。

`/route status` 是 **宿主前缀 + 插件命令名 + 子命令** 的示例。前缀直接读 NoneBot 的 `COMMAND_START`，插件不另设前缀。若宿主已有 `COMMAND_START=["!", "!!"]`，把 `STRATEGY_ROUTER_COMMAND` 设为 `assist`，则使用 `!assist status` 或 `!!assist status`。旧部署需要保留旧命令名时设置 `STRATEGY_ROUTER_COMMAND=ai`。

插件回复跟随 Alconna 使用的 Tarina 当前语言，不再单独配语言。若宿主已启用 Alconna 的 `lang` 内置插件，可用 `/lang list nonebot_plugin_strategy_router` 查看语言包、`/lang switch zh-CN` 或 `/lang switch en-US` 切换。切换影响共享 Tarina 的整个进程，不是个人语言偏好。管理动作名固定，确认和拒绝同时接受中英文，不改写业务消息。

[插件入口](src/nonebot_plugin_strategy_router/__init__.py)按模式导入[管理命令](src/nonebot_plugin_strategy_router/commands/control.py)和[自然消息](src/nonebot_plugin_strategy_router/events/mention.py)模块。两个模块直接使用 `config.py` 已读取的 `plugin_config` 声明 Matcher。Matcher 使用 `Option`、`Args` 和 `@route.assign()` 解析并分派操作；`dispatch(command=True)` 复用同一份 Alconna 声明。模型只看[共享分类规则](src/nonebot_plugin_strategy_router/providers/routing.md)和过滤后的输入，参见[输入输出契约](docs/integration.md#4-分类输入与输出)。

| 模式 | 行为 |
| --- | --- |
| `mention` | 启用后的默认模式。`on_message()` 接收 `to_me()` 的非命令消息，`on_alconna()` 只处理下表中的管理命令。补参和确认直接回复。 |
| `command` | 安装管理命令和业务显式声明的快捷命令，普通消息由宿主自行调用 `dispatch()`。 |
| `api_only` | 不注册任何消息与命令入口；宿主自行使用 `dispatch()`，不会自动解析 `/route` 子命令。 |

发送 `/route` 或 `/route --help` 查看按当前语言生成的帮助。每条消息只允许一个操作；组合、重复操作及附带文件的命令不会执行。命令名可配置，前缀跟随宿主 `COMMAND_START`。

| 命令 | 作用 |
| --- | --- |
| `/route new` | 暂停当前活动任务并清除待确认，下一条普通消息重新选路。命令本身不带需求。 |
| `/route status`、`/route tasks` | 查看当前状态、异常提示或本人可见的任务列表。 |
| `/route resume <短ID>` | 恢复唯一匹配的任务，不自动重做上次调用。 |
| `/route cancel` | 绕过业务队列，取消当前绑定、排队消息及未发回复。不能撤回已经发生的外部操作。 |
| `/route forget` | 二次确认后清除本会话本地任务、历史及待发内容，不删除平台消息。 |

`/route forget` 在默认模式下可直接回复“确认”或“否”。只安装管理入口时，用 `/route forget yes` 或 `/route forget no`，只对本会话尚未过期的清理请求有效。其他插件的命令留给它们自己的 Matcher；宿主自定义的正则或裸词指令需要通过优先级和阻断协调，详见[接入说明](docs/integration.md)。

## 同一套 Provider 配置

内置 Provider 共用一个配置档。密钥通过宿主环境注入，不要提交到仓库。以下示例选用兼容 Responses API 和严格 JSON Schema 的网关，模型名以网关实际支持为准。

```dotenv
STRATEGY_ROUTER_ENABLED=true
STRATEGY_ROUTER_PROVIDER=openai
STRATEGY_ROUTER_MODEL=your-model-name
STRATEGY_ROUTER_BASEURL=https://gateway.example/v1
# STRATEGY_ROUTER_KEY=
# STRATEGY_ROUTER_REASONING_EFFORT=low
```

`BASEURL` 是 API 根地址，不含 `/responses` 或 `/systemone`。不设时根据 Provider 选默认值。思考等级也是可选项；不填写就不传 `reasoning`，`none` 则明确发送 `effort=none`。只有模型和网关支持时才填写。需要使用宿主代理时另设 `STRATEGY_ROUTER_TRUST_ENV=true`。

切换 Jev 时请整组替换，移除之前的网关地址、模型和凭据，不要只改 Provider 名称：

```dotenv
STRATEGY_ROUTER_ENABLED=true
STRATEGY_ROUTER_PROVIDER=jev
# STRATEGY_ROUTER_KEY=
```

Jev 默认使用 `https://api.typesafe.ai/v1` 和 `jev-1.14.0`，也可以用相同的 `BASEURL`、`MODEL` 覆盖。Jev 不发送 `reasoning`，只有需要调节拒识策略时才配置 `STRATEGY_ROUTER_JEV_MIN_PROB` 和 `STRATEGY_ROUTER_JEV_MIN_MARGIN`。旧环境变量请按[迁移表](docs/operations.md#网关和代理)改名。

## 开发

源码、测试和示例统一使用 **Black 120 列**，与 VS Code 的 `ms-python.black-formatter` 配置一致。Ruff 负责静态检查和导入顺序，不再作为第二套格式化器。CI 以 `pyproject.toml` 为准，不依赖本地 `.vscode` 目录。`on_route` 显式列出可选参数，包中包含 `py.typed`；见[能力与限制](docs/integration.md#on_route-支持哪些-matcher-能力)。

```shell
python -m pip install -e ".[dev,sqlite]"
python -m ruff check src tests examples
python -m black --check src tests examples
python -m pytest -q
uv build
```

测试使用临时 SQLite、真实 NoneBot 事件链和模拟的消息发送及 HTTP 服务，不需要模型凭据。详见[验收边界](docs/design.md#11-可执行的验收清单)。许可证：[MIT](LICENSE)。
