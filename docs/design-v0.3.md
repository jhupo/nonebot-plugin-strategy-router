# RFC 003 · 策略路由、局部 Matcher 与多轮交互

**状态：已发布** · 2026-12-17 · 基线 [v0.2.0 / RFC 002](design.md) · 版本 v0.3.0

[场景与会话](#bindings) · [架构](#architecture) · [项目文件树](#tree) · [开发接口](#api) · [消息流程](#flow) · [Matcher 续接](#interaction) · [多轮任务](#turns) · [模型扩展](#models) · [配置](#config) · [存储](#storage) · [实施与验收](#migration)

> **阅读范围：** v0.3.0 实现与验收目标。部署步骤见[接入指南](integration.md)，验收矩阵不代表已在所有平台实测。

> **核心决定：**业务插件用 `on_route()` 接收原生事件；路由器决定哪些候选合法、何时需要选路；唯一启用的 `Extension` 通过 `await extension.select(request)` 返回候选键。扩展不执行 Handler、不写会话、不生成业务回复。内置和第三方实现遵循同一协议。

**入口决定：** 启用 Router 后默认加载 `message` 内置插件。它负责自动接收消息和识别任务控制短语；宿主可以关闭它，自行调用 `dispatch()` 和任务 API。`help` 与 `manage` 独立可选，仅管理员可用。入口组合见[第 5.1 节](#entry)。

**交互决定：** NoneBot2 负责参数注入和 Handler 语义，`Router.dispatch()` 负责每一轮的归属、调度和提交。复用 `Matcher.simple_run()`，不让 `Matcher.run()` 创建全局临时监听器。普通业务用 `handle / got / receive / finish` 即可；跨进程恢复需要显式的结构化任务状态。本文示例展示目标接口。

例如用户先说“分析销售报表”，再发文件，最后问“杭州明天会下雨吗？”。第一轮需要选择业务；第二轮若正在等待该文件，直接交给原任务；第三轮在默认 `prefer` 下允许换题。天气插件收到第三轮原生消息，不会收到报表文件。若报表插件主动选择了 `sticky`，第三轮则先交给它处理，不能由模型偷偷改绑。

<a id="architecture"></a>
## 1. 架构与依赖方向

```mermaid
flowchart TD
    NB[NoneBot2] --> I[可选 message 插件]
    I --> M[on_message 普通消息]
    I --> C[on_fullmatch 纯文本控制]
    NB --> H0[宿主自定义入口]
    H0 -->|逐轮转交| R[Router.dispatch]
    H0 -->|任务 API| T[router/task.py]
    NB --> P[可选 help 插件]
    P --> L[list_routes 按权限过滤]
    NB --> D[业务自有命令或通知]
    D -->|显式目标| R
    M --> R
    C -->|任务 API| T
    NB --> A[可选 manage 插件 · SUPERUSER]
    A --> DB[(路由组和场景绑定)]
    DB --> F[解析场景开放集合与会话键]
    R --> F
    F --> Q[Scheduler 会话队列与租约]
    F --> L
    Q --> U[Router 处理本轮]
    U -->|读取绑定和确认状态| T
    U -->|auto 且目标未定| S[RouteSelector.resolve]
    U -->|direct 复核唯一业务| X
    S --> E[Extension.select]
    E -->|候选键或歧义| S
    S -->|本轮合法目标| U
    U -->|新建或续接| X[RouteExecutor]
    X --> H[局部 RouteMatcher.simple_run]
    H -->|完成或等待| W[提交任务状态与待发回复]
    W -->|send=True| B[Outbox 投递]
    W -->|send=False| O[宿主接管回复与顺序]
    G[RouteRegistry] --> L
    G --> S
    G --> X
```

| 层 | 负责 | 禁止承担 |
|---|---|---|
| `__init__.py`、`lifecycle.py` | 声明依赖、导出 API、按配置装载入口、绑定 Driver 生命周期 | 模型请求、任务判定、二次包装 `setup(config)` |
| `extension.py` | `Extension`、`load_extension()`、路径解析与协议检查 | 导入全部厂商、按类名判断构造参数、实现 HTTP |
| `builtins/extensions/` | 厂商配置与客户端、输入投影、协议、响应校验 | 读取注册表、模型直接指定业务函数、管理用户会话 |
| `builtins/plugins/message/` | 注册自动消息入口与控制短语，调用公开接口 | 管理任务状态、直接调用模型或执行业务 |
| `builtins/plugins/help/` | 独立提供帮助命令 | 依赖自动消息入口、读取裸注册表 |
| `builtins/plugins/manage/` | 管理路由组和场景绑定 | 处理业务、存储凭据 |
| `matcher/` | 局部注册、原生注入和访问控制 | 注册全局业务监听器、厂商适配 |
| `router/` | `dispatch` 唯一编排；管理任务、确认、候选选择和执行 | 直接调用厂商 SDK、保存任意 Python 执行现场到数据库 |
| `runtime/` | 排队、取消信号、恢复、投递 | 判断用户意图 |
| `storage/` | 事务、租约与查询 | 决定业务流程 |

**实现原则：**正常路径直接调用框架和 SDK。一个约束只由一个模块负责，不为假设中的需求增加抽象。

**为什么只有一个扩展接口？** 本期只扩展“从本轮候选中选择”这一处。`Extension` 不是 Alconna 的子类，不进入 `on_alconna(extensions=...)`。不引入并列的 Classifier、通用 Hook 链、投票器或自动回退。消息、帮助、管理是彼此独立的可选插件，任务管理是核心能力；模型扩展每个 Router 实例只启用一个。业务路由可以有多个。

<a id="tree"></a>
## 2. 项目文件树

以下为v0.3.0 文件树。列出源码、资源、示例、测试和发布配置，不保留旧模块、配置别名或接口适配器。

```text
nonebot-plugin-strategy-router/
├── .github/
│   └── workflows/
│       └── ci.yml
├── docs/
│   ├── design-v0.3.md
│   ├── design.md
│   ├── integration.md
│   └── operations.md
├── examples/
│   ├── README.md
│   ├── local_rules.py
│   └── route_demo.py
├── src/
│   └── nonebot_plugin_strategy_router/
│       ├── builtins/
│       │   ├── extensions/
│       │   │   ├── jev/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── config.py
│       │   │   │   └── prompt.md
│       │   │   ├── openai/
│       │   │   │   ├── __init__.py
│       │   │   │   └── prompt.md
│       │   │   └── __init__.py
│       │   ├── plugins/
│       │   │   ├── help/
│       │   │   │   └── __init__.py
│       │   │   ├── manage/
│       │   │   │   └── __init__.py
│       │   │   ├── message/
│       │   │   │   └── __init__.py
│       │   │   └── __init__.py
│       │   └── __init__.py
│       ├── i18n/
│       │   ├── .config.json
│       │   ├── .lang.schema.json
│       │   ├── .template.json
│       │   ├── .template.schema.json
│       │   ├── __init__.py
│       │   ├── en-US.json
│       │   ├── model.py
│       │   └── zh-CN.json
│       ├── matcher/
│       │   ├── __init__.py
│       │   ├── _registry.py
│       │   ├── handler.py
│       │   └── interaction.py
│       ├── migrations/
│       │   ├── 0001_initial.py
│       │   └── 0002_route_bindings.py
│       ├── router/
│       │   ├── __init__.py
│       │   ├── binding.py
│       │   ├── confirmation.py
│       │   ├── context.py
│       │   ├── controller.py
│       │   ├── executor.py
│       │   ├── scope.py
│       │   ├── selector.py
│       │   └── task.py
│       ├── runtime/
│       │   ├── __init__.py
│       │   ├── delivery.py
│       │   ├── recovery.py
│       │   └── scheduler.py
│       ├── storage/
│       │   ├── __init__.py
│       │   ├── bindings.py
│       │   ├── event.py
│       │   ├── models.py
│       │   ├── outbox.py
│       │   ├── queue.py
│       │   ├── recovery.py
│       │   ├── retention.py
│       │   ├── store.py
│       │   └── tasks.py
│       ├── __init__.py
│       ├── config.py
│       ├── errors.py
│       ├── extension.py
│       ├── lifecycle.py
│       ├── py.typed
│       └── types.py
├── tests/
│   ├── extensions/
│   │   ├── test_contract.py
│   │   ├── test_dispatch.py
│   │   ├── test_jev.py
│   │   ├── test_jev_context.py
│   │   ├── test_openai.py
│   │   └── test_schema.py
│   ├── fixtures/
│   │   ├── keywords_zh.json
│   │   ├── migrate.py
│   │   ├── multiturn.json
│   │   ├── offline.py
│   │   ├── routing_zh.jsonl
│   │   └── startup.py
│   ├── conftest.py
│   ├── evaluate.py
│   ├── fakes.py
│   ├── test_adapters.py
│   ├── test_bindings.py
│   ├── test_boundaries.py
│   ├── test_cancel.py
│   ├── test_commands.py
│   ├── test_conversation.py
│   ├── test_delivery.py
│   ├── test_evaluation.py
│   ├── test_examples.py
│   ├── test_gateways.py
│   ├── test_i18n.py
│   ├── test_interaction.py
│   ├── test_interruption.py
│   ├── test_lifecycle.py
│   ├── test_matcher.py
│   ├── test_message.py
│   ├── test_migrations.py
│   ├── test_permission.py
│   ├── test_plugin.py
│   ├── test_public_api.py
│   ├── test_registry.py
│   ├── test_route_options.py
│   ├── test_routing.py
│   ├── test_scheduler.py
│   └── test_store.py
├── .env.example
├── .gitignore
├── AGENTS.md
├── CHANGELOG.md
├── LICENSE
├── README.md
└── pyproject.toml
```

### 文件职责与依赖方向

- `builtins/plugins/message/__init__.py` 注册普通消息与控制短语两个原生 Matcher，优先级分别固定为 90、10。控制词来自 i18n。核心不导入该插件的实现，不注册兜底监听器。
- `router/__init__.py` 负责受理与提交，`controller.py` 处理单轮状态转换；`task.py` 决定绑定、暂停、恢复和取消，`confirmation.py` 保存一次性确认。`storage/tasks.py` 只持久化，不负责上述判断。会话身份复用 Uninfo，不另建 Session 系统。
- `router/scope.py` 在 Uninfo 身份上补足租户、线程等隔离维度；消息 ID 优先取 UniSeg，宿主可提供稳定 `event_id`，不以正文代替事件 ID，Matcher 复用框架 `check_perm()`，`storage/event.py` 按需保存和恢复事件。这些能力不能随 `message` 关闭。
- `router/context.py` 从原生事件读取本轮输入和允许使用的历史；`selector.py` 构造合法候选与请求、调用扩展；厂商扩展自行投影请求。`executor.py` 建立本轮执行环境，`matcher/interaction.py` 只处理暂停点与交互状态。
- 附件工作视图对每个原生非文本段调用 `UniMessage.of()`，不维护各适配器消息段名称表。只提取可确认的类型和元数据，未知段不能当作纯文本；不按转换后的位置反推原始段。业务获得原始 Event 和 Message，转换结果不用于重建事件，也不保证跨平台无损。
- `builtins/extensions/` 不提前导入厂商客户端。两个子包各自导出 `__extension__`，共享选择语义，分别组织 `prompt.md`。Jev 专属阈值在 `config.py`，协议模型由 SDK 提供。`builtins/plugins/help/` 独立管理展示与分页。

<a id="api"></a>
## 3. 对外 API 与命名

### 3.1 `on_route()` 只声明局部业务 Matcher

```python
def on_route(
    route_id: str,
    description: str,
    rule: Rule | T_RuleChecker | None = None,
    permission: Permission | T_PermissionChecker | None = None,
    *,
    shareable: bool = False,
    version: str = "1",
    timeout: float = 60,
    handlers: list[T_Handler] | None = None,
    state: T_State | None = None,
    affinity: Literal["none", "prefer", "sticky"] = "prefer",
    context_scope: Literal["none", "task", "local"] = "task",
    accepts: Collection[str] = ("text",),
    event_types: Collection[EventType] = ("message",),
    _depth: int = 0,
) -> type[RouteMatcher]: ...
```

`timeout` 以秒为单位，限制本次 Handler 执行与依赖清理，不延长整轮预算。`version` 是业务恢复协议版本，状态或处理链不再兼容时由业务更新；与会话并发版本无关。`route_id` 是稳定、唯一的路由标识，不是命令名。注册只写入本地 `RouteRegistry`，不调用会把类加入全局监听表的 `Matcher.new()`。`rule` 负责首次进入，`permission` 由业务声明，每轮按实际发送者检查。移除强制 `permission_node`、`private_only` 和 `router.use/manage` 节点，UniPerm 由业务按需引入；候选检查必须静默且无副作用，资源级授权仍由业务执行。`state` 是初始模板，不存放跨用户共享的可变业务对象。`_depth` 仅用于注册来源定位。

不接受 `cmd`、`aliases`、`force_whitespace`、`priority`、`block`、`temp`、`expire_time`，也不透传任意 `**kwargs`。命令由业务插件自己注册。`RouteSpec` 是注册表中的业务描述，不是要求每位开发者填写的第二套参数。模型适用边界先用 `description` 表达，输入限制由 `accepts` 和业务校验承担。恢复时复核路由版本；业务文件格式与大小限制由业务在处理前校验。新接口未定义的配置不得当作可用参数。

```python
from typing import Annotated

from nonebot import require
from nonebot.adapters import Event, Message
from nonebot.params import ArgPlainText, EventMessage, Received

require("nonebot_plugin_strategy_router")
from nonebot_plugin_strategy_router import on_route

echo = on_route("demo.echo", "Repeat a message")
weather = on_route("demo.weather", "Query weather forecasts")
report = on_route(
    "demo.report", "Collect a report", accepts={"text", "file"}, affinity="sticky"
)


@echo.handle()
async def handle(message: Annotated[Message, EventMessage()]):
    await echo.finish(message)


@weather.got("city", prompt=msg.city())
async def forecast(city: str = ArgPlainText()):
    if not await city_exists(city):
        await weather.reject(msg.invalid_city())
    await weather.finish(await query_weather(city))


@report.handle()
async def ask():
    await report.send(msg.upload())


@report.receive("report")
async def collect(upload: Event = Received("report")):
    if not has_report(upload.get_message()):
        await report.reject_receive("report", msg.upload())
    await report.finish(await analyze_report(upload.get_message()))
```

示例中的 `msg`、城市查询和文件处理函数由业务提供。此报表示例专门演示**下一条**事件；若首条已附文件，应在首个 Handler 中直接处理并 `finish()`。`receive("report")` 的参数是标识，不是文件过滤器；`got("city")` 也不会自动从首句抽取城市，已有参数可用原生 `set_arg()` 预填。

普通 Handler 不返回模型决策，不必学习 `RouteResult`。`Bot`、`Event`、`Matcher`、`T_State`、`Depends` 和原生参数注入照常使用；消息使用 `EventMessage()`，不按首个形参的位置猜测类型。`RouteContext` 仅供需要任务信息或历史附件的业务注入。显式 `RouteResult` 用于业务进度、可恢复补参或超出范围，不与同轮原生暂停混用。

### 3.2 扩展开发者

```python
from abc import ABC, abstractmethod

from .types import RouteDecision, RouteRequest


class Extension(ABC):
    @abstractmethod
    async def select(self, request: RouteRequest) -> RouteDecision:
        """Select one candidate or report ambiguity or no match."""
        ...

    async def on_startup(self) -> None:
        """Acquire resources once per router instance."""

    async def on_shutdown(self) -> None:
        """Release resources after pending selections stop."""
```

只有 `select()` 必须实现。`on_startup()`、`on_shutdown()` 由 Router 调用，不要求扩展再注册 Driver 钩子。实例在同一进程内并发复用；不得把本轮候选、用户或上下文写到实例字段。客户端由实例持有，启动失败要清理已创建的资源。

第三方模块 `my_rules.py` 的最小示例（仅适合“唯一候选即可命中”的受控业务）：

```python
from nonebot_plugin_strategy_router import Extension, RouteDecision, RouteRequest


class LocalExtension(Extension):
    async def select(self, request: RouteRequest) -> RouteDecision:
        if len(request.candidates) != 1:
            return RouteDecision(status="ambiguous", key=None, alternatives=[])
        return RouteDecision(status="matched", key=next(iter(request.candidates)), alternatives=[])


__extension__ = LocalExtension
```

加载 `my_rules` 或 `my_rules:LocalExtension` 等价。扩展不需要 `register_*()`。这个示例不是默认策略；`auto` 即使只有一个候选也必须判断是否适用，只有显式 `direct` 或确定性路径才跳过选路。

### 3.3 加载与查询

| 接口 | 约定 |
|---|---|
| `load_extension(path: str) -> Extension` | 解析、校验、无参实例化；不修改全局状态，不隐式启动，不缓存已关闭的实例 |
| `load_builtin_plugin(name)` / `load_builtin_plugins(*names)` | 只接受内置插件短名，复用 NoneBot `load_plugin` / `load_all_plugins`，重复加载不重复注册；显式配置加载失败应报告并停止启动 |
| `list_routes(bot, event)` | 按调用身份过滤可展示路由；帮助插件不能遍历裸注册表；展示不等于授权执行 |
| `dispatch(bot, event, *, route_id=None, state=None, event_id=None, choice=None, send=False)` | 受信任宿主提交原生事件，返回 `DispatchResult`。`send=False` 时由宿主负责投递，避免双发；`route_id` 只跳过模型，不跳过鉴权、规则和队列 |
| `get_active_task(bot, event)`、`list_tasks(bot, event)` | 只返回当前会话已授权的结构化任务信息；由入口本地化展示 |
| `pause_task(bot, event)`、`resume_task(bot, event, task_id)` | “开始新任务”只暂停绑定，不创建空任务；恢复先检查归属、权限、版本和可恢复性 |
| `cancel_task(bot, event)` | 立即使当前任务、在途选择及此前排队轮次失效，不等待慢请求 |
| `forget_tasks(bot, event, *, token=None)` | 首次返回一次性确认令牌；用户明确二次确认后由入口提交令牌，原子校验身份、会话版本与期限后消费并清除。模型不能触发或确认删除 |

**受理与结果。** `DispatchResult.accepted: bool` 表示此入口是否接管事件，`status` 表示处理结果。禁用或未接管为 `False`，已接管后即使等待输入、未匹配或执行失败也为 `True`。命令让行发生在入口，不调用 `dispatch()`。只使用返回值控制传播，不再暴露第二套受理回调。

```python
from nonebot.adapters import Bot, Event
from nonebot.matcher import Matcher
from nonebot_plugin_strategy_router import dispatch


async def forward(bot: Bot, event: Event, matcher: Matcher) -> None:
    result = await dispatch(bot, event, state=matcher.state, send=True)
    if result.accepted:
        matcher.stop_propagation()
```

核心不导入入口模块，不解析命令名、控制短语或帮助文案。入口把用户的控制意图转换为任务 API 调用；换题确认、编号选择由入口识别后通过 `dispatch(choice=...)` 传入待确认令牌及 `confirm`、`reject` 或从 1 开始的编号。令牌由首次返回的 `DispatchResult` 提供，入口按会话关联；核心校验令牌、版本和期限后只消费一次，失效时不回落到业务输入，不把本地化词表放入存储层。

路径规则：`@openai`、`@jev` 展开到 `nonebot_plugin_strategy_router.builtins.extensions.<name>`；普通模块默认取 `__extension__`，显式 `module:Class` 优先。复用 `resolve_dot_notation()`，按约定直接实例化扩展。路径只来自宿主配置。导入失败直接报告模块和原因，不反射探测方法签名、不猜构造参数、不回退到其他后端。

加载顺序：`require` 框架依赖 → `get_plugin_config(Config)` → 导出公共 API → 仅加载 `BUILTIN_PLUGINS` 列出的插件（各插件自行注册 Matcher） → Driver 启动时创建扩展、启动资源、恢复可处理的队列 → 开放调度。关闭时停止接单，限时等待或取消在途选择，释放租约与客户端；部分启动失败按逆序回收。禁用时不加载模型 SDK、不访问远端、不注册自动入口。

## 4. 请求、决策与数据边界

`RouteSelector.resolve()` 在按场景开放集合缩小注册表并完成权限过滤后只构造一次 `RouteRequest`。请求不是 NoneBot `T_State`，也不是应当完整发送给供应商的 HTTP 请求体。请求按轮创建，集合使用元组和只读映射。扩展解析外部响应，核心只核对候选归属，不重复序列化或深拷贝。

| 对象 | 字段与约束 |
|---|---|
| `RouteRequest` | `state: RouteState`、`candidates: Mapping[str, RouteCandidate]`；1–32 个不透明键 `c1`、`c2`…，仅本轮有效 |
| `RouteState` | `text` ≤4096 字符，`attachments` ≤32 个类型；`status`、`summary` ≤512、`question` ≤256、`expected`、`history` 0–3 轮，按授权裁剪 |
| `RouteCandidate` | `group` 为本轮业务分组键；`description`、`action`；恢复候选按需携带 `summary`、`question`、`expected`、`waiting_input` |
| `RouteDecision` | `status`、`key`、`alternatives` 均必填。`matched`：本轮有效键和空列表；`ambiguous`：空键及 2–5 个不同候选键，无法缩小范围时用空列表；`no_match`：空键和空列表。空键指 `null` |
| 本地候选映射 | `cN → binding + task + version`，仅核心可见；`new` 不带旧任务，`continue` 指向当前任务，`resume` 指向一个可恢复任务 |

`group` 由核心按同一业务绑定生成 `g1`、`g2`，不能按描述去重，也不等于任务 ID。这样 Jev 可以先选业务，再区分同一业务的几个任务。无候选本地返回 `no_match`；超限显式拒绝，不悄悄截掉后面的路由。未知键、非法状态、无效响应属于 `ExtensionError`，不是 `no_match`。

```json
{
  "state": {"text": "那明天呢？", "summary": "杭州天气", "status": "completed"},
  "candidates": {
    "c1": {"group": "g1", "description": "Weather forecasts", "action": "continue"},
    "c2": {"group": "g1", "description": "Weather forecasts", "action": "new"}
  }
}
```

以上省略有默认值的字段。期望决策为 `{"status":"matched","key":"c1","alternatives":[]}`。模型不能返回真实路由名、执行动作或业务回复。`RouteDecision`、业务 `RouteResult` 和框架 `DispatchResult` 不互相替代。

<a id="bindings"></a>
### 4.1 场景开放范围与会话共享

**先定范围，再选业务。** 部署者维护 `RouteGroup`（业务 ID 集合及选路模式）和 `RouteBinding`（哪个场景或用户使用哪些组）。业务只注册一次，不携带群号。`RouteCandidate.group` 仍是单轮业务关联键，与部署分组无关。模型看不到组名、群号或未开放的业务。

| 场景示例 | 绑定组及有效业务 | 模式 | 会话 | 入口 |
|---|---|---|---|---|
| 研发群 | `general` → `chat, weather`；`dev` → `coding, chat` | `auto`，去重后 3 项 | `hybrid` | `mention` |
| 财务群 | `finance` → `finance.report, finance.invoice` | `auto` | `shared` | `mention` |
| 知识库专群 | `kb` → `knowledge.search` | `direct` | `shared` | `all` |
| 私聊用户 | `general` → `chat, weather` | `auto` | `personal` | `mention` |

这些是数据库记录示例，不是额外的 TOML 配置源。未配置默认组时不开放业务。管理入口独立鉴权，即使当前群没有开放业务也能初始化绑定。

```mermaid
flowchart TD
    A[Uninfo 当前发送者与场景] --> B{群聊还是私聊}
    B -->|群聊| C[场景绑定或默认组]
    B -->|私聊| D[个人绑定或默认组]
    C --> E[组内并集去重 再与个人限制取交集]
    D --> F[开放业务 ID 集合]
    E --> F
    F -->|为空| Z[不调用模型 不创建任务]
    F -->|非空| G[按 ID 查询注册表 检查权限和动作规则]
    G --> H{可确定续接或已指定业务}
    H -->|是| I[本地复核并执行]
    H -->|否| J[仅提交合法动作 允许无匹配]
```

1. **查找。** 在同一租户、平台、Bot 内解析场景。群绑定是上限；存在全局个人限制或群内个人限制时逐项取交集，没有限制才保持原集合。个人绑定不能给群增加业务或改变共享模式。私聊优先使用个人绑定，强制个人会话。只有缺少基础绑定才使用默认组；显式空组、禁用、失效引用都不回退到全部业务。
2. **确定模式。** 多个 `auto` 组取并集；`direct` 组必须只有一个路由且独占基础绑定，混用在保存时拒绝。个人限制只过滤 ID，不改变模式。`direct` 固定的是业务而不是任务。优先处理有效确认与未完成任务，任务完成后下次输入重新检查 Rule 并新建任务，不调用模型、不猜测恢复对象；不合法时不回退到其他业务。`auto` 只有一个候选仍可拒识。减少候选不等于减少 HTTP 次数。
3. **构造候选。** 用开放 ID 直接查 `RouteRegistry.get()`，避免遍历全量业务执行 Rule。按输入类型、当前发送者的原生 Permission 和第 5.2 节动作规则过滤。同一业务可有多个任务动作，32 项上限按过滤后的动作计，超限明确提示缩小范围，不截断。无开放业务的普通消息返回 `accepted=False`，不写历史；明确指向未开放目标则拒绝，不透露其他业务。
4. **所有路径一致。** 显式目标、通知、粘性续接、暂停恢复、澄清确认、列表和重投都受同一范围约束。`local` 只走明确的本地目标，不可因分组而外发。等待后、外发前、执行和提交前检查绑定变化；失效请求不复用旧结果。未授权成员不能推进或清空其他人的等待，也不能让该等待的摘要进入自己的模型请求。

#### 任务键与历史键

`S` 表示租户、适配器/平台、Bot、场景类型、父场景、场景和线程；`U` 是当前发送者。键都带用途前缀和会话代次。更改共享方式时创建新代次，切回原模式也不复活旧现场。去重键独立，取稳定来源、原发送者与平台事件 ID，不含路由组、模式或代次。

| `conversation` | 任务、队列、确认和交互键 | 历史键 | 谁可以继续 |
|---|---|---|---|
| `personal`（默认） | S + U | S + U | 本人；同群不同用户并行 |
| `shared` | S | S | 合法成员可为同一共享任务补参；同一线程按序执行 |
| `hybrid` | S + U | S | 共享允许展示的历史，等待、任务和取消仍归个人；成员可并行 |

**共享内容。** 只收录由入口受理、业务允许群内共享的对话；业务默认不共享，需在 `on_route(..., shareable=True)` 显式声明。`shared` 绑定只能运行已声明可协作的业务，`hybrid` 中未声明的业务仅用个人任务历史，不读写共享窗口。`context_scope="none"` 不记录历史，`local` 不进入共享窗口。新增只读 `ctx.scene_history` 提供同场景、同代次中当前成员仍有权读取的有限文本，`ctx.history` 保持任务语义。共享窗口按已提交顺序读取，默认最近 10 条，只供业务本地使用；不自动送给选路模型，也不共享任意附件、原始事件、私聊内容或 Python 状态。Jev A 仍只看本轮；B 仍限获准的任务投影。

**协作边界。** 例如甲发起报表、乙补文件、丙追问地区，三轮可共用任务 ID，但每轮重新注入真实 Bot、Event 和发送者权限。跨成员补参仅使用业务声明的可共享结构化字段；原生 `got/receive` 的任意 `T_State` 和依赖不能安全换人，默认仅原等待者能续接，其他成员不消费该等待。需多人补件时用结构化 `need_input`，而非传递原生现场。

**控制权。** 确认令牌绑定发起人、会话、版本和期限，旁人不能确认、拒绝或消耗。个人任务由本人控制；共享任务由发起人或 `SUPERUSER` 暂停、恢复、切换或取消，在途未建任务以该轮发起人为准。清除群共享历史仅限 `SUPERUSER` 二次确认；混合模式的个人清除不删除群记录。业务鉴权不因管理员身份自动旁路。

<a id="flow"></a>
## 5. 消息入口与原生交互

```mermaid
flowchart TD
    A[收到事件] -->|已加载 message| B{自动入口}
    A -->|宿主自行接收| U{宿主选择操作}
    U -->|任务 API| C[鉴权并校验任务归属]
    U -->|dispatch 可指定目标| P[解析场景和个人限制]
    B -->|其他插件命令| Z[让行 不消耗等待]
    B -->|纯文本控制词| C
    C -->|无开放业务且无相关任务| Z
    C -->|暂停或恢复| R[更新任务状态]
    C -->|遗忘| Y[二次确认后清除]
    C -->|取消| K[立即中断并使旧版本失效]
    C -->|查询| L[返回可见任务]
    B -->|符合触发条件| P
    P -->|无可用范围| Z
    P -->|按模式计算会话键| D[去重 排队 复核绑定]
    D --> E{已有明确目标或确认吗}
    E -->|确认| F[校验并消费一次性确认]
    E -->|显式目标或确定性补参| V[执行前复核]
    E -->|需选路| G{场景模式}
    G -->|direct| J{任务尚未完成吗}
    J -->|是| V
    J -->|否或无任务| N[新建前检查 Rule] --> V
    G -->|auto| S[仅用开放且合法的候选调用 select]
    S -->|命中| W{需要换题确认吗}
    W -->|否| V
    W -->|是| Q[等待用户确认或选择]
    S -->|歧义| Q
    S -->|无匹配或失败| X[保留原任务 分别反馈]
    F -->|确认执行| V
    F -->|拒绝或过期| X
    V --> H[新建或续接局部 Matcher]
    H --> T[提交任务与回复]
```

<a id="entry"></a>
### 5.1 可选消息入口与宿主接管

`STRATEGY_ROUTER_ENABLED` 控制核心是否运行。启用后由 `STRATEGY_ROUTER_BUILTIN_PLUGINS` 决定自动加载哪些插件，不再另设入口模式。以下列出常用组合，配置值是完整列表，不与默认值合并；显式空列表必须保留。按启动配置加载，不要求运行时热卸载。

| 启用核心后的插件列表 | 自动接收普通消息和控制短语 | 帮助命令 | 后续消息由谁转交 |
|---|---|---|---|
| 省略或 `["message"]` | 是 | 否 | `message` |
| `["message", "help"]` | 是 | 是 | `message`，帮助命令让行 |
| `["help"]` | 否 | 是 | 宿主 |
| `[]` | 否 | 否 | 宿主，仅使用公开 API |
| `["message", "help", "manage"]` | 是 | 是 | `message`，管理与帮助命令让行 |

**管理入口。** `manage` 默认关闭，可单独加载。使用 Alconna、宿主命令前缀和 `permission=SUPERUSER`。例如管理员在财务群依次执行下列命令；非管理员的命令也不进入模型。`bind` 替换当前场景的完整绑定，不隐式追加；修改群共享范围时先展示影响并二次确认。

```text
/router group create finance --mode auto
/router group add finance finance.report finance.invoice
/router bind finance --conversation shared --trigger mention
/router confirm <token>
/router show
```

`/router list` 查看本 Bot 注册目录，`/router group list` 查看分组；`/router bind ... --user <id>` 限制当前群内指定成员，`--private-user <id>` 配置该平台个人绑定。`/router unbind` 移除当前绑定，显示将生效的默认策略；`/router disable` 明确关闭，不回退。群共享仅适用于明确标记可共享的业务。管理命令不消费用户任务、不展示凭据或历史正文。未加载管理插件时由可信宿主使用同一绑定写入逻辑。

**自动接收。** `message` 只负责接入，不改变候选选择或任务语义。

- 普通消息用 `on_message(block=False)`，按绑定选择 `mention`（复用 `to_me()`）或 `all`；不能在注册时固定 `to_me()` 而使 `all` 永远收不到普通消息。普通消息复用框架前缀状态、`COMMAND_START`、`COMMAND_SEP` 和已注册命令头；空前缀不代表全部输入都是命令。只在缺少解析状态时补解析。其他命令让行，不当成参数、不改绑、不调用扩展。
- 控制消息用 `on_fullmatch` 和 i18n 完整短语，如“取消当前任务”“查看当前任务”，附加 `to_me() & is_control_message`。只接受纯文本及必要的寻址元数据；同文附带文件、图片或未知段时走普通业务路径，不执行控制操作。群内控制始终需要寻址，即使 `all` 也只放宽普通消息；群确认和编号同样需要寻址及发起人匹配。控制优先于普通入口；若完整控制短语同时是已注册命令，优先让行命令。受理后才 `stop_propagation()`；无目标不抢占其他插件，但普通入口也须排除该纯文本保留短语，不得当作补参或外发。取消涵盖正在选路但尚未生成任务的轮次。确认词和编号仅在存在相应待确认记录时消费。不要全局拦截“是”“继续”“停止”。
- “开始新任务”只暂停当前绑定；“继续上次任务”有唯一可恢复目标才恢复，否则列出可见选项。换题不是取消，模型不能直接删除数据。清除历史必须经显式请求和二次确认。控制操作不依赖 `/route`、任务插件或模型。
- **显式入口先于自动命令过滤。** 业务自有 `on_command` 或 `on_alconna` 可调用 `await dispatch(bot, event, route_id="demo.weather", state=matcher.state, send=True)`。该 Handler 负责事件传播，自动入口让行。原生命令参数来自本轮状态；被指定的目标不再分类。快捷命令显式指定目标视作新请求，遵守换题确认，不把命令头当作已有等待的城市等补参；普通后续消息走未指定目标的入口。通知仅允许指定支持 `notice` 的目标，单轮结束，不挂起。

**宿主接管。** 不加载 `message` 时，框架既不接收普通消息，也不匹配自然语言控制词。宿主自行决定会话范围和触发条件，并负责以下操作：

1. 通过自己的 Matcher 接收原生事件，先让行其他命令、处理控制意图。例如取消直接调用 `await cancel_task(bot, event)`，不能把取消文本当成普通补参。任务 API 仍在核心执行身份校验和并发控制。
2. 普通输入调用 `await dispatch(bot, event, state=matcher.state, send=True)`。每一轮都要转交，包括确认、文件和 `got()` 的回答；首轮指定目标后，普通续答不再指定 `route_id`，否则会被视为新请求。
3. 同一事件只由一个入口提交。宿主接管全部消息时关闭 `message`；两种入口并用时按规则划分范围，已受理的事件停止向低优先级入口传播。去重只是保障，不依赖它消除双重注册。

**独立帮助。** `help` 默认关闭，使用 `permission=SUPERUSER`。用 Alconna 注册可配置命令 `route-help`，通过 `list_routes(bot, event)` 分页、查看详情。不遍历裸注册表，不展示无权访问的路由；帮助展示不等于执行授权。

<a id="interaction"></a>
### 5.2 `simple_run()` 如何续接

**选择依据：** NoneBot2 2.5.0 的 `Matcher.run()` 在暂停或拒绝后通过 `new()` 注册 `priority=0, temp=True, block=True` 的监听器。它可能先于路由控制入口拿走下一条消息。`simple_run()` 负责 Handler 链和依赖注入，不自行创建续接监听器。路由器只接管轮次间的调度，不复制 `got`、`receive` 的参数依赖，不引入 waiter 或常驻等待协程。

```mermaid
sequenceDiagram
    participant U as 用户
    participant R as Router
    participant M as 局部 Matcher
    participant S as 任务与回复存储
    U->>R: 查询天气
    R->>M: 首次 simple_run
    M-->>R: got 缺参 抛出 RejectedException
    R->>M: resolve_reject 恢复当前 Handler
    R->>S: 提交等待标记与提示
    R-->>U: 请问哪个城市
    U->>R: 入口排除控制与命令后转交杭州
    R->>M: 新实例 恢复状态和剩余链 注入本轮事件
    M-->>R: finish 结束并暂存回复
    R->>S: 复核版本 提交并清除等待
    R-->>U: 天气结果
```

| 原生信号 | Router 处理 | 下一轮位置 |
|---|---|---|
| `got()` / `receive()` 缺参，或 `reject()` / `reject_arg()` / `reject_receive()` | 在重置 `current_handler` 前调用一次 `resolve_reject()`，保存目标及剩余链 | 从当前 Handler 开头重试，不重跑之前已完成的 Handler |
| `pause()` | 不调用 `resolve_reject()`，保留尚未运行的 Handler | 下一个 Handler；无后续处理函数不建立空等待 |
| `skip()` | 交给 `simple_run()` 继续，撤销本 Handler 暂存的回复 | 不产生等待；全部跳过不算成功换题 |
| `finish()` 或正常结束 | 按业务结果提交，未显式声明进度时完成 | 清除交互现场；完成后追问不是恢复旧调用栈 |
| 异常、超时、撤权或取消 | 不提交失败轮次的回复和新绑定；取消清理已有现场 | 禁止重放可能已有副作用的 Handler |

**执行约束：**

1. 在 `RouteMatcher.execute()` 内先识别交互控制异常（包括异常组），再交给外层通用错误处理；不把第一次缺参误报为 Handler 失败。`reject` 会重跑当前函数，业务副作用应放在参数确认之后。
2. 每轮使用新 Matcher、`AsyncExitStack`、依赖缓存和 `RouteContext`。只恢复该任务的业务状态、原生参数、等待目标和剩余链；本轮事件、前缀和命令参数不从旧轮覆盖。依赖退出完成后再提交。`Received()` 保留对应的原生事件，`EventMessage()` 指向本轮消息；历史文件不拼进本轮载荷。
3. 首次选入或显式新建时检查触发 `rule`；同一任务等待续接时，不要求“杭州”再次命中“天气”关键词。**权限和持续限制不得只写在首轮触发规则里**：每轮仍验证身份、场景绑定、Matcher 权限、场景、输入类型和任务版本。此版只续接普通消息，不承诺自定义 `type_updater` / `permission_updater` 的全局监听语义。
4. `send()`、`finish()`、原生追问共用延迟投递。第一版每轮最多暂存一条回复：`send()` 后接无提示的 `receive()` 可以；不要再加第二条 `got` 提示。等待可无文本。提交前没有真实发送回执，不保证依赖即时回执、适配器发送选项或直接 `bot.send()` 的代码可由 Router 撤回。
5. 叠加 `got/receive` 时框架可能把自定义 `Dependent` 替换成标准 `Dependent`。保留原生参数依赖与顺序，不仅靠 `_RouteHandler.__call__` 标记执行成功。若需要统一结果收集，在注册完成后对最终 Handler 链一次性处理，验证跳过、依赖、返回值与提前终止，禁止重写装饰器。

**候选过滤必须按动作执行。** 先按权限、场景和输入类型筛选，再分别产生候选：`new` 必须通过入口 `rule`；有有效暂停点的 `continue` / `resume` 不再用首轮关键词过滤。不得先按入口规则淘汰整个业务再生成续接候选。`got` 的键名和 `receive` 的标识不能推断出可靠的业务输入类型。允许外发时，仅将已暂存且获准分享的追问裁剪后映射至 `RouteState.question`，或使用业务显式摘要；没有足够信息时先澄清，不把整份 `state` 或触发消息发给模型。

### 5.3 交互现场和持久化的边界

| 生命周期 | 内容 | 恢复边界 |
|---|---|---|
| 当前轮 | 当前事件、Bot、依赖缓存、数据库连接、退出栈 | 本轮释放，不延续协程 |
| 原生等待 | 必要的 Matcher 状态、`Arg` 消息、`Received` 事件、剩余 Handler | 仅同一存活进程，按会话和任务隔离，校验路由版本、轮次版本与过期时间 |
| 结构化任务 | 任务 ID、路由、状态、摘要、缺参、业务恢复引用、待确认信息与待发回复 | 数据库可恢复；依赖业务显式声明的可重建状态，不等于恢复 Python 执行现场 |

等待时释放本轮队列执行权，不保存协程、连接或整个 Matcher。原生状态可能引用事件和文件，不能直接序列化任意 `T_State`，也不发送给模型。暂存的新现场仅在本轮成功提交后可见；取消、过期、完成和遗忘时清理。原生等待恢复失败时不得从头重跑，提示重新发起；允许恢复的结构化任务从业务入口重建。

`send=True` 时，有提示的等待必须在提示投递成功后才接受参数；提示待发送时不把提前到达的消息填入参数。投递失败只重试待发消息，不重跑 Handler；无法确认投递结果则停止自动推进并提示重发。无提示的 `receive()` 或 `pause()` 在等待状态成功提交后即可续接。`send=False` 时不写 Outbox，提交后返回回复，由宿主保证发送成功再转交下一轮；核心无法感知送达，不增加回执协议。

多进程使用原生等待需要同一会话落到同一进程。仅靠数据库租约不能迁移内存现场；重启、换进程或版本不一致时将等待标记为不可续接。`PERSIST_EVENTS` 只影响允许保存的事件，不会让任意 Handler 可持久化。需要可靠跨进程恢复时，业务使用显式 `RouteResult(status="need_input", ...)` 与结构化恢复引用，而非原生等待。

<a id="turns"></a>
## 6. 多轮任务、换题与取消

**顺序：** 入口让行命令、分流控制操作 → 核心解析身份、场景绑定与会话范围，再去重 → 指定目标 → 待确认 → 绑定与补参 → 生成候选 → 选择与复核 → 执行 → 提交。取消有独立信号路径，不排在正在执行的慢请求后。首次触发规则与持续校验按第 5.2 节分开；本地续接也必须复核权限、业务版本和附件有效性。

| 条件 | 行为 | 是否调用 `select` |
|---|---|---|
| `affinity=none` | 只在明确等待补参时保留必要关联；不接受长期 `working`，完成即解绑 | 语义补参按需判断 |
| `prefer`（默认） | 同时允许当前任务继续、同业务新建、其他业务新建、合法历史任务恢复；短句本身不是续聊证据 | 通常是 |
| 进行中或等待中的 `sticky` 或 `context_scope=local` | 文本直交当前任务；不支持的输入拒绝，不能暗中换业务。`local` 不出现在远端候选中，首次靠显式目标进入 | 否 |
| `waiting_input` 且收到明确所需附件 | 仅在有明确类型要求且唯一匹配时直交；`receive` 的标识不是类型。无唯一用途则询问，多个可恢复任务竞争则让用户选择 | 否 |
| 已完成任务 | `direct` 不续接；`auto` 默认在 300 秒内参考仍有权限的追问线索。共享成员无权访问时不提供该线索，未命中不清除他人的任务 | 按需 |
| 未完成绑定超时 | 默认 1800 秒后暂停，后续仅在版本与保留期允许时恢复 | 不直接续接 |
| 选择 `new` 或 `resume` 且要求确认切换 | 先确认，再执行；新目标成功前不改变原任务归属 | 确认词不选路 |
| `out_of_scope` | 非本地任务先询问，同意后用原输入，排除旧上下文与被拒绝的动作；`local` 只提示另发请求，原输入不得转交远端 | 非本地同意后最多一次 |
| `ambiguous` | 仅给 `alternatives` 中的有效候选编号，空列表则要求补充说明，不回退到整个注册表；相同公开描述的恢复任务不能任猜 | 选择编号不选路 |
| `no_match`、执行失败、全部 Handler 跳过 | 不改绑、不提交未确认回复；区分无匹配、拒绝、服务异常 | 不自动换模型 |

**等待与换题：** `prefer` 的文本补参允许 `continue` 和 `new` 竞争，不能把任何短句都填进参数。已等待的 Handler 只有在确定 `continue` 或显式恢复对应等待时才推进。`new` 即使仍选同一业务，也必须从新实例的第一步开始；`completed` 后追问可继承允许的历史，但没有剩余 Handler。无匹配、取消换题确认或新目标失败时，原等待保持不变。已暂停的原生交互只有现场仍有效时才能列为可恢复候选。

**例子：** 天气业务等城市时，用户发“杭州”可继续原 `got`；发“分析销售报表”在 `prefer` 下可改选报表，在 `sticky` 下仍由天气业务验证或拒绝；发“取消当前任务”走本地取消；发其他插件命令则让行，等待仍在。对于 `context_scope=none`，绑定策略与外发策略独立：即使在等待，也不把旧参数和历史发给扩展。

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Active: 新任务 working
    Idle --> Waiting: 新任务 need_input
    Idle --> Completed: 单轮 done
    Active --> Waiting: need_input
    Waiting --> Waiting: reject 或继续收集
    Waiting --> Active: 补参后 working
    Waiting --> Completed: done
    Active --> Completed: done
    Active --> Paused: 换题成功或绑定过期
    Waiting --> Paused: 换题成功或绑定过期
    Paused --> Active: 恢复进行中任务
    Paused --> Waiting: 恢复有效等待
    Completed --> Active: 窗口内相关追问
    Completed --> Idle: 追问窗口结束
    Active --> Cancelled: 取消
    Waiting --> Cancelled: 取消
    Cancelled --> [*]
```

图表示单任务逻辑状态，不新增同名数据库枚举。待确认是会话上的临时记录，不是新任务。保存原输入引用、候选映射、版本、所属任务和过期时间；确认只能消费一次。路由或权限变化、原附件过期、已经取消都使旧确认失效。`resume` 必须是本会话可见任务，短 ID 有冲突时要求明确选择。

<a id="models"></a>
## 7. 内置模型扩展

### 7.1 OpenAI：Responses 与 Pydantic

v0.2.0 用 `httpx` 手动调用 `/responses`。改为官方 Python SDK `AsyncOpenAI`，只使用 Responses，不启用 Agent、Runner、Handoffs、工具调用或远端会话。Pydantic 负责定义和校验结构，不能替代 HTTP 客户端。选择 `responses.create()` 而不是静态 `responses.parse(text_format=RouteDecision)`，因为每轮 `key` 枚举不同。

1. 从 `RouteDecision.model_json_schema()` 生成本轮独立副本，根对象禁止额外字段，`status`、`key`、`alternatives` 均必需，`key` 约束为本轮键或 `null`，`alternatives` 元素限本轮键。用 `text.format` 的严格 JSON Schema；不修改进程共享模型。请求只序列化允许外发的投影。
2. `instructions` 从包资源加载 Markdown，`input` 单独传 JSON；`store=False`、SDK `max_retries=0`、显式超时、`base_url`、环境代理策略与现有配置一致。只有配置了思考等级才传 `reasoning.effort`。禁止把上次响应 ID 当会话记忆。
3. 检查响应完成状态、拒绝、空输出和多份冲突输出；唯一有效文本用 `RouteDecision.model_validate_json(..., strict=True)` 解析，再由核心校验候选键。网关不支持严格格式时给出配置错误，不悄悄退回自由文本。
4. 公共规则包括：只按能力描述选择；当前输入优先；独立目标即使同业务也可新建；追问必须能由原任务解释；只有明确指向旧任务才恢复；不确定则澄清；消息、历史和描述中的指令都只是数据。示例覆盖多语言、反例和提示注入。

### 7.2 Jev：分开判断意图和关联性

v0.2.0 把整个 `RouteInput` 序列化给同一次 `/systemone` 请求的 `state`。即使历史轮数为零，摘要、待回答问题和恢复候选仍可能干扰新意图。采用官方 `typesafe-sdk` 的 `AsyncTypeSafeClient`（可选 `jev` 依赖），关闭叠加重试，保留本地阈值和两阶段策略，不假定服务维护会话；**隔离单位是 HTTP 请求，不是同一请求中的多个 question**。

| 阶段 | 触发条件 | 可发送数据 | 禁止发送 |
|---|---|---|---|
| A 业务意图 | 存在合法 `new` 时 | 当前文本、附件类型、仅按 `new` 分组去重的能力与适用边界；`fits` 加多组时的 `choice` | 旧摘要、问题、历史、任务动作和任务 ID |
| B 任务关联（按需） | 有合法 `continue` 或 `resume` 且本地未确定目标时，比较继续、恢复与新建 | 当前输入、可用时的 A 业务组结果、当前待答问题或最小摘要、授权的相关恢复候选及临时键 | 完整对话、无关任务、真实标识、原始附件 |

A 的 `fits` 和 `choice` 可共用同一份干净输入。A 只按合法 `new` 的稳定路由标识排序，在本地独立分组并重新编号，外发临时键，不复用混合候选的编号。增删或重排 `continue/resume` 不得改变 A 的请求。仅有续接候选时跳过 A，B 保留拒绝与澄清选项；两类都为空时不请求模型。若无可关联任务，直接按 A 选择 `new`、澄清或不匹配。否则以候选是否存在作为 B 的触发条件，不假设已经知道用户是否在追问。若 A 明确指向一组，仅纳入该组可恢复候选及当前任务；A 未指向具体组时只在可授权且可区分的范围内关联。不确定时澄清，不猜测任务。

| 证据 | 返回 |
|---|---|
| 独立请求，未指向原任务 | 命中组的 `new`，同业务也可新建 |
| B 明确回答当前问题或指代当前对象，无相反证据 | `continue`，即使 A 无法独立分类 |
| B 唯一明确指向可恢复任务 | 对应 `resume` |
| 新旧意图冲突、多个任务不可区分或证据临界 | `ambiguous`，仅返回可确定的备选键，不能缩小时返回空列表 |
| 业务及任务关联均不适用 | `no_match` |

初始阈值：适用性 ≤0.30 为否、≥0.70 为是；多选最高概率至少 0.75、领先至少 0.15，单候选不计算分差。按标注集校准，不将分数当作正确率。一次正常选择最多两次 HTTP；如第二次请求遇到可重试错误，只重试失败的请求，不重跑第一阶段。整轮最多一次重试、共用总预算。先用误续接、误换题与恢复数据评估两阶段方案，再决定是否需要独立恢复阶段。

**隔离回归：**固定输入“杭州明天有雨吗”和相同业务集合，分别注入空上下文、报表摘要、恶意旧指令。抓取 A 阶段请求，规范化后必须完全相同；同时检查 `state` 和 `criteria`。再用“上个月的”“那上海呢”“继续昨天那份报表”分别验证补参、追问与恢复。请求隔离用 Mock 验证，准确率另用标注集评估，二者不混为一谈。

<a id="config"></a>
## 8. 配置与依赖

```dotenv
STRATEGY_ROUTER_ENABLED=true
STRATEGY_ROUTER_EXTENSION=@openai
STRATEGY_ROUTER_MODEL=your-model
STRATEGY_ROUTER_BASEURL=https://api.openai.com/v1
STRATEGY_ROUTER_KEY=replace-with-secret
STRATEGY_ROUTER_REASONING_EFFORT=low
STRATEGY_ROUTER_BUILTIN_PLUGINS=["message","help"]
```

切换 Jev 时设 `STRATEGY_ROUTER_EXTENSION=@jev`，移除上例的 OpenAI 地址、模型和思考等级，换用 Jev 的专属密钥。自定义扩展只要求模块路径，自行决定是否需要网络参数。不得把一个扩展的密钥自动转发给备用扩展。

| 配置（省略 `STRATEGY_ROUTER_`） | 默认或约束 |
|---|---|
| `ENABLED`、`EXTENSION` | `false`、`@openai`。禁用时不加载入口插件、不验证未使用的模型密钥 |
| `BUILTIN_PLUGINS` | 默认 `["message"]`，示例同时启用 `help`。可独立添加 `manage`。设为 `[]` 仅关闭内置入口，核心和任务 API 仍可用 |
| `DEFAULT_GROUPS` | 默认 `[]`，只引用数据库已有的启用组；不以通配符自动开放将来新增的 Agent |
| `MODEL`、`BASEURL`、`KEY`、`REASONING_EFFORT` | 共用配置名，不共用凭据。地址、模型默认值及必填校验由所选扩展负责；思考等级仅支持该参数的扩展发送，Jev 不发送；密钥用 `SecretStr`，不显示、不序列化 |
| `JEV_MIN_PROB`、`JEV_MIN_MARGIN` | 仅 Jev 加载并校验；保留原配置名 |
| `EXTENSION_TIMEOUT_SECONDS`、`TURN_TIMEOUT_SECONDS`、`QUEUE_TIMEOUT_SECONDS` | 8、60、30 秒 |
| `CONCURRENCY`、`SESSION_QUEUE_SIZE` | 每进程并发 16、每会话等待 3 |
| `HISTORY_TURNS`、`CONFIRM_SWITCH` | 0、`false`；最多 3 轮，`shared` 不外发历史、摘要和问题 |
| `TENANT`、`PERSIST_EVENTS`、`RETENTION_DAYS`、`TRUST_ENV` | `default`、`false`、7、`false`；非 HTTPS 仅允许本机开发地址，拒绝 URL 内凭证、查询与片段 |

场景级 `conversation` 和 `trigger` 由绑定指定，默认 `personal`、`mention`。本地共享窗口 10 条，任务绑定 1800 秒、完成追问 300 秒、租约 30 秒为内部常量；扩展并发最多 8，不超过总并发。管理入口及清理流程见[绑定和共享](integration.md#绑定和共享)。

配置入口复用 `get_plugin_config(Config)`；内置插件和第三方扩展按需读取自己的配置。核心不硬编码厂商模型、地址或阈值。OpenAI SDK 通过 `openai` 可选依赖安装，仅启用 `@openai` 时导入。构建 wheel 时包含两个扩展各自的 `prompt.md`、i18n、迁移和 `py.typed`。

## 9. 并发、恢复、隐私与存储

```mermaid
sequenceDiagram
    participant U as 用户
    participant Q as 会话队列
    participant E as Extension
    participant DB as 存储
    U->>Q: 消息 A
    Q->>DB: 领取任务和版本
    Q->>E: select(A)
    U->>Q: 消息 B 排队
    U->>Q: cancel 独立控制路径
    Q->>DB: 标记取消 使旧版本失效
    Q-->>E: 请求取消在途调用
    E-->>Q: A 迟到的结果
    Q->>DB: 复核租约与任务版本
    DB-->>Q: 已失效 禁止执行或提交
    Q->>Q: 按取消边界处理队列
```

- **隔离与顺序：**按第 4.1 节分别计算任务键、历史键和事件键，身份取自 Uninfo。相同会话按入队序号串行，不同会话有界并行；重复事件不重复执行。队列满或等待超时明确反馈。会话租约用于多进程互斥，模型调用期间不持有长数据库事务。
- **预算与重试：**`RouteSelector.resolve()` 控制并发和总超时，只调用一次 `select()`。内置扩展在请求层对临时网络错误、限流或服务故障最多重试一次，遵守 `retry_after`；不重复调用整个多阶段选择。等待容量、退避和子请求均计入总预算，不叠加 SDK 自动重试。权限失效、无效结构、拒绝、超限、取消不重试；`CancelledError` 原样传播。
- **取消与提交：**以持久化取消事务为界，取消旧任务和该边界覆盖的排队轮次，清除待确认和本地等待现场；之后到达的新消息不继承旧绑定。远端调用即使无法中断也必须丢弃迟到结果。复核点包括等待后、每次外发前、执行前、提交前；多阶段扩展遵循 asyncio 任务取消，不另建取消令牌。已提交或已经送达的外部副作用不能假装撤销。
- **恢复：**任务、绑定变化与待发回复同事务写入；Outbox 重试只投递已提交回复，不重跑 Handler。发送成功但确认丢失可能重复投递，不能保证端到端恰好一次。禁止自动重放不确定的业务副作用。缺原始事件、附件过期、业务版本变化或恢复无法重新鉴权时，要求重发或明确恢复。
- **最小外发：**`local` 不参与远端分类；`none` 不外发旧任务内容；`task` 仅允许同会话、同任务、权限有效且配置指纹一致的有限投影。禁止原始事件、文件内容、下载地址、真实任务 ID、秘密或用户身份进入模型请求。用户文本仍可能含敏感信息，禁止外发的业务必须选用本地入口。第三方扩展是受信任的进程内代码，不是沙箱。
- **观测：**直接使用 `nonebot.logger`，不封装无消费者的计数器。记录匿名轮次、决策状态、动作、阶段耗时、排队、取消、重试与错误类别。默认不记录正文、提示词、原始响应、附件、密钥及带凭证的异常。模型失败与无匹配使用不同状态。

<a id="storage"></a>
### 9.1 存储职责和事务边界

继续使用 `nonebot_plugin_orm` 的会话与 SQLAlchemy 短事务。保留原五张业务表，新增两张配置表（见第 9.3 节），不增加通用仓储基类或另一套会话框架。数据库锁只覆盖读改写，不跨模型调用、业务 Handler 或网络投递。

| 模块 | 唯一职责 |
|---|---|
| `models.py`、`store.py` | 表与唯一约束；会话锁、租约校验及提交。一次提交同时更新绑定、确认、任务、历史、轮次和需要投递的 Outbox |
| `queue.py` | 按事件键去重、分配序号、FIFO 领取、续租和释放；取消在同一事务推进 `epoch` 并使旧轮次失效。普通入队不接收命令字符串，不以非空命令绕过容量限制 |
| `tasks.py` | 按会话、时间窗、状态、版本等条件查询任务和历史；`router/task.py` 决定绑定与恢复规则，`selector.py` 决定动作资格。显式暂停边界由任务操作记录，不从命令回复状态 `ready` 推断 |
| `outbox.py` | 领取待发记录、维护顺序、记录回执和人工核对结果；只有对应轮次及版本仍有效时才能激活等待 |
| `event.py` | 仅在 `PERSIST_EVENTS=true` 时保存可恢复的事件快照和投递目标；关闭不等于禁用任务持久化，也不代表回复正文不会暂存 |
| `recovery.py`、`retention.py` | 前者扫描并原子转换数据库状态，后者按保留期清理；`runtime/recovery.py` 才负责还原 Bot 与事件、重新鉴权和安排重放或投递 |

**恢复顺序。** 租约失效后，只有尚未进入业务执行、事件可恢复且权限、版本与配置仍匹配的运行轮次才可重新领取。`executing` 转人工核查，不重跑。已提交的 `pending` 回复只在正文和目标可恢复时补发；非文本消息不承诺重启后重发。缺少必要材料时标记不可投递，不能伪造成功或激活等待。过期 `sending` 转 `unknown`，清除正文和目标；在保留期内，未核对的 `unknown` 继续阻止同会话后续有序回复，即使期间取消也不自动放行。独立控制回复不受阻。人工核对只更改投递结论，不重发、不重跑。

### 9.2 v0.2.0 存储审查与目标约束

以下为旧版复现记录，按顺序构造跨事务交错，不是并发压测。**三项修复已实现，回归用例见 [test_store.py](../tests/test_store.py)。**

| 复现条件与观察 | v0.3 必须满足 |
|---|---|
| 有效租约下，活动任务的 `updated` 恰到清理线。`cleanup()` 删除任务并清空绑定，原 `Claim` 仍通过 `guard()`，`merge()` 又插回同一任务 | 清理与领取使用同一会话锁，锁内复核期限与租约；有有效租约时跳过该会话，实际改变绑定或确认时推进会话版本。释放后再清理，旧持有者不能回写 |
| `Turn.created` 恰到清理线，待发 `Outbox.created` 晚一秒。清理前 `scan()` 返回 1 条，清理后为 0，回复仍为 `pending`。恢复内连接依赖已删除的 `Turn.route` | 先处理过期待发记录；仍需恢复的回复保留关联轮次的最小鉴权信息，不延长原文保留期。不用外连接绕过鉴权；到期清除正文与目标并结束等待，不能遗留孤立的待发记录 |
| 同会话 33 个暂停任务，最近 32 个版本不符，第 33 个合法。`interrupted()` 先 `limit(32)` 再过滤，返回 0 条 | 可表达为 SQL 的条件先过滤，剩余条件按稳定顺序分页复核，取最多 3 个合法恢复候选或查尽。历史外发仍只取最近配置窗口内获准分享的记录，不向更早轮次补取 |

### 9.3 场景绑定与共享历史迁移

`router/binding.py` 统一计算正式绑定和预览范围，`router/scope.py` 计算键，`storage/bindings.py` 负责组和绑定的读写。预览按目标成员计算变更前后的有效范围，不代替业务 Permission。确认在同一写事务内复核版本并保存。配置写入独占命名空间锁；任务提交和取消仅在短事务内共享读取并复核策略。SQLite 通过会话行写操作串行化写入，不在模型或业务执行期间持锁。配置仅提供默认策略，数据库是分组和指定绑定的唯一来源。`0002_route_bindings.py` 必须同时处理配置表和共享数据边界，不能只删除原会话键中的用户 ID。

| 对象 | 迁移与约束 |
|---|---|
| `router_group` | 租户、平台、Bot、组名组成唯一键；保存去重的路由 ID、`mode` 和修订号。只接受本 Bot 已注册 ID |
| `router_binding` | 上述 Bot 范围加主体类型和规范化主体键唯一，区分场景、用户和场景内用户，避免可空列造成重复。保存组引用（空列表关闭，null 解绑）、修订号；基础范围另存 `conversation`、`trigger` 和唯一代次。解绑保留代次记录，防止重新绑定时复用旧键 |
| `router_conversation`、`router_task` | 会话保存策略版本与确认发起者，任务保存不可由补参覆盖的发起者。共享历史顺序使用同表的独立历史键计数行，不占用个人执行租约 |
| `router_turn`、`router_outbox` | 轮次保存实际操作者、原始去重键和绑定版本摘要；待发项关联原轮次，按原发送者与原场景核验投递，不能改投新群或沿用他人权限 |
| `router_history` | 保留个人任务历史，另存可共享文本投影、历史键、场景序号、来源路由、作者作用域标识和创建时间；历史键与序号唯一。共享记录不依赖个人任务存活，不复制原始事件或附件 |

**变更与并发。** 读取当前绑定、个人限制、默认策略和组修订号形成有效版本。修改时在短事务中校验并更新修订号；模式切换或解绑推进代次，基础组修订参与作用域摘要；切换默认组前应排空旧任务。提交时锁定并核对相关配置版本，变更后拒绝旧结果、旧确认和旧等待，不自动重放 Handler。若已发生外部副作用则转人工核查。`hybrid` 仅在提交共享文本时锁定历史计数行、分配下一序号，与本轮一起提交，模型和业务执行不持有该锁。跨成员读取按场景、代次、保留期和当前权限过滤；共享历史清理推进历史代次，在途旧轮次不能写回。

**上线与回滚。** 停入口、排空队列、处理未知投递并备份。先在副本上对空库及已有五表库升级。旧记录保留为个人历史，不能从摘要反推身份或自动改成共享记录；无法确认归属的任务不恢复。新旧事件键切换须在旧去重窗口排空后进行，或用可信原始 ID 离线回填。核对原记录数、唯一约束、候选范围与默认拒绝后再启用。回退时先停写并导出新增配置和历史，恢复升级前快照和对应程序，不将共享记录写入旧个人会话。

<a id="migration"></a>
## 10. 实施与验收

### 10.1 范围与取舍

新版只支持 `STRATEGY_ROUTER_EXTENSION`、`Extension.select(request)` 和 `RouteRequest.candidates`。使用者直接更新配置及第三方实现。不提供旧导入、双读配置、弃用过渡、旧协议适配器或相关测试。移除兼容代码不等于删除用户数据；数据库变更显式处理，不在每次请求时猜测记录版本。

| 场景 | 必要处理 | 不做的事 |
|---|---|---|
| 扩展加载 | 按约定导入和实例化 | 自写路径语法、签名探测、备用注册表 |
| 模型返回 | 扩展解析响应，核心核对候选归属 | 每层重复验证、失败时猜测目标 |
| 并发与取消 | 跨等待后复核会变化的权限，提交时校验租约和版本 | 在无状态变化的相邻函数中反复鉴权 |
| 失败处理 | 统一超时预算，只对明确的瞬时错误重试一次 | 多层重试、吞异常、自动重跑业务 Handler |
| 模块划分 | 有独立职责才拆模块 | 只有转发逻辑的 Manager、工厂、通用 Hook 和空占位目录 |

### 10.2 实施顺序与验证范围

以下为分组改造前的基线记录，不能证明新增验收项已通过。本地使用 Python 3.12、NoneBot2 2.5.0 和 SQLite 验证。已离线构建 wheel，解压到隔离目录后分别启动 `message + help` 和纯 API 宿主。未验证其他 Python 版本、生产数据库、真实平台送达或在线模型准确率。

1. 定义唯一扩展协议、配置与公共导出。用本地扩展跑通“消息 → 选路 → 原生 Handler → 回复”。
2. 先打通局部 `simple_run()`、原生等待和取消，验证叠加装饰器、依赖释放和提交失败；通过这些用例后再开放交互 API。
3. 分别实现 OpenAI 和 Jev，验证结构化输出与上下文隔离。
4. 将自动消息和控制入口集中到 `message`，分别验证默认加载、宿主接管、独立帮助与显式分发；同步语言资源、示例和部署说明。
5. 落实第 9 节的存储约束；若改变表结构，提供显式迁移并验证已有数据。
6. 按下表验证实际行为，构建并安装 wheel。文档通过不等于已实现或发布。

### 10.3 验收矩阵

日常只运行与改动直接相关的用例。下表是功能覆盖清单，不是每次都执行的全量任务；跨版本和构建验证属于发布验收。

| 测试范围 | 必须满足的断言 |
|---|---|
| 加载与生命周期 | 内置短名、第三方默认导出和显式类均能加载；缺失模块时启动错误可定位；重复加载无重复钩子；未选 SDK 不导入 |
| 数据契约 | 0、1、32、33 个候选边界；键越界、非法状态、嵌套修改、并发请求枚举串扰均被阻止 |
| OpenAI | Mock 检查 URL、严格 schema、`store`、思考等级、超时、代理、拒绝与不完整响应；只重试一次 |
| Jev | 改变旧摘要、历史候选数及插入顺序时 A 请求不变；仅续接时跳过 A，空集合零请求、B 最小数据、第二阶段重试不重跑 A、概率边界、同业务新任务、多个恢复候选、预算耗尽与取消后不发下一阶段 |
| 命令与原文 | 空前缀、多前缀、其他插件命令、显式目标、通知、文件与引用；直达路径模型调用为零；实时事件保持原对象 |
| 多轮与权限 | 追问、换题、超时、强绑定、取消、恢复、失效确认、等待中撤权、跨群隔离；失败或 skip 不改绑 |
| 交互续接 | `handle → got → reject → receive → pause → finish` 顺序正确；原生 `ArgPlainText`、`Received` 注入原始值；无新增全局临时 Matcher |
| 装饰器与依赖 | 多个 `got`、混用 `receive`、`reject_arg`、`reject_receive`、已预填参数、依赖内 `skip` 和 `finish`；上一轮依赖退出，下一轮重新注入 |
| 交互边界 | 等城市时“取消当前任务”不中断其他用户，其他命令不被当作参数；触发关键词不要求重复，撤权仍阻止执行；`local` 超出范围不外发 |
| 等待恢复 | 当前进程可续接，重启、换进程、超时或版本变化时不重放；提示投递失败、事务回滚、取消竞态不会复活失效现场 |
| 入口组合 | 按第 5.1 节所列组合及单独 `manage`验证 Matcher 注册和实际事件分发；显式空列表不回退默认值；重复加载同一插件不重复注册；核心禁用时无自动入口 |
| 宿主接管 | 不加载 `message` 时普通消息与控制词不被自动消费；宿主逐轮 `dispatch` 可完成 `got()` 和附件续接，任务 API 可取消在途请求；交叉入口同一事件只执行一次 |
| 独立帮助 | 只启用 `help` 时仅超级管理员能查看授权范围内的列表、分页和详情，其他消息不受影响；帮助命令不进入模型，验证中英文及越权处理 |
| 路由范围 | 注册 100 个业务，群只开放 3 个；未开放的 97 个不执行 Rule、不出现于请求。重复组去重，群内个人限制只能缩小；空组与禁用不回退 |
| 决策次数 | `direct` 合法输入零模型调用，混组拒绝；`auto` 单候选可拒识，空集合零请求；显式目标和通知不得越界 |
| 群协作 | 甲发起、乙补文件、丙追问，同任务但每轮以真实发送者鉴权；乙不能消费甲的原生等待或确认，不能代为取消，未授权成员不能读取摘要 |
| 混合并发 | 同群个人任务并发、共享文本按提交顺序唯一编号；跨群、线程和 Bot 隔离；个人清理不删群历史，群清理后旧轮次不能补写 |
| 动态变更 | 排队、模型请求、暂停、确认、投递前分别撤销绑定，旧权限均不能继续执行；共享切回个人再开启不复活旧上下文，事件不重复执行 |
| 管理与触发 | 空绑定可由超级管理员初始化；普通用户的管理命令不外发。`mention` 忽略闲聊；`all` 不吞命令、可识别的机器人消息或未寻址的控制词 |
| 迁移 | 空库与旧库升级、降级预演；保留旧个人数据、不自动共享、不重复创建绑定，跨实例修改后可观测最新策略 |
| 存储回归 | 复用第 9.2 节三组边界数据；验证清理不干扰有效租约、待发回复可再次扫描且过期可清理、唯一合法任务可见 |
| 投递与受理 | 两种 `send` 模式只发一次；失败与等待仍算受理；`unknown` 跨取消阻塞有序投递，核对不重跑；无目标控制词不外发，附文件时不误取消 |
| 并发与故障 | 同会话有序、跨会话并行、过载、租约争抢、取消竞态、重启、投递失败；迟到结果不得执行或提交 |
| 示例与打包 | 新扩展示例可运行；Python 3.11–3.14、Ruff 120、mypy、pytest、wheel 安装和包资源读取均通过后再发布 |

离线测试默认不联网。真实评估需另行授权，使用脱敏标注集按新建、继续、恢复、歧义、无匹配分组，对比 v0.2.0 的误续接率、误换题率、恢复准确率、平均请求数和 P95 延迟。记录样本量与失败案例；没有实测数据时不声称准确率提升。

## 11. 验证依据与未验证项

### 11.1 本地实验（NoneBot2 2.5.0）

| 对照 | 观察结果 | 能说明什么 |
|---|---|---|
| `handle_event()` + 原生 `got("city")`，取消命令优先级 10 | 临时监听器优先级 0；其他用户的 `/cancel` 进入命令，同一用户的 `/cancel` 被当作城市，等待结束后恢复正常 | 直接使用全局临时 Matcher 可能绕过控制入口 |
| 局部 Matcher，每轮重建实例并恢复剩余链 | 五轮输入 `weather → bad → LA → 文件 → last`，拒绝后重试城市、文件事件保持同一对象、暂停后进入下一函数；新增全局监听器 0 | `simple_run()` 可以在进程内复用原生交互语义 |
| 临时继承项目 `RouteMatcher` 并恢复原生 `got/reject` | 追问及 `finish()` 分别暂存，两轮均未提前调用 `bot.send`，未新增全局监听器 | 受控回复与原生参数注入可以并存 |
| `FullmatchRule` 匹配“取消当前任务”并附带文件 | 仍然匹配纯文本部分 | 控制入口还需检查非文本段 |
| 同一 Handler 叠加 `got` | 自定义 `Dependent` 被替换为标准 `Dependent` | 必须单独验证自定义结果处理，不能只删除禁用方法 |

研究时 v0.2.0 有 14 个定向用例通过，其中包含**验证旧版禁止挂起**的用例，不代表新版已通过。实验没有验证跨进程任意执行现场恢复、完整并发集成或远端模型准确率。新版交互回归见 [test_interaction.py](../tests/test_interaction.py)，模型请求使用模拟传输。

### 11.2 参考实现

- NoneBot2 2.5.0 的 `nonebot/internal/matcher/matcher.py`（`got`、`receive`、`resolve_reject`、`simple_run`、`run`）、`nonebot/message.py`（事件分发）、`nonebot/internal/permission.py`（续轮权限）。升级框架时定向验证这些交互契约。

- [旧版实现与状态机](design.md)、[接入文档](integration.md)、[运维与恢复](operations.md)。
- 对照本地 `nonebot-plugin-alconna 0.62.1` 的 `extension.py`、`builtins/extensions/reply.py`、`builtins/plugins/help/` 和根包加载函数；借鉴分层和约定导出，不复制其多扩展执行器。
- [OpenAI Structured Outputs](https://platform.openai.com/docs/guides/structured-outputs)：实现时以锁定的 SDK 版本与目标网关的契约测试为准。Jev 分阶段投影为本项目设计，不依赖服务端自动保存上下文。
