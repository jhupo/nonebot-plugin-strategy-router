# 更新记录

## [0.4.0] - 2026-12-18

- 新增默认关闭的 `STRATEGY_ROUTER_ENABLE_IMAGES`。OpenAI 和 Jev 可根据纯图、多图及图文选路，业务仍接收原始消息。
- 支持 PNG 和 JPEG，每次选路最多 4 张、合计 10 MiB。直达与明确补件不额外上传；取图后复核权限。
- 第三方扩展通过 `supports_images = True` 声明支持图片，从 `request.images` 读取本轮数据。启用前请阅读[图片输入与外发范围](docs/integration.md#图片输入与外发范围)。

## [0.3.0] - 2026-12-17

- 破坏性变更：统一使用 `on_route()`，支持业务 `timeout`；`RouteResult.message` 替代 `display_text`，`DispatchResult` 替代 `TurnResult`。移除业务校验及结果透传字段，见[迁移说明](docs/operations.md)。
- 修正直达任务完成后的规则复核、共享任务取消归属、未寻址确认及空场景控制让行。绑定预览按目标成员计算，确认及任务提交时复核配置。
- 新增路由组、场景与成员绑定、直达模式及可选 `manage`。默认不开放业务，升级需运行 `0002_route_bindings` 并配置绑定。
- 支持个人、群共享、混合会话。业务使用原生 `permission=`，不再强制依赖 UniPerm。
- Jev 改用 `jev` 可选依赖中的官方 SDK；合并调度配置，入口优先级、租约和任务窗口改用内部默认值。
- 用 `Extension.select()` 替代 Provider；OpenAI 使用官方异步 SDK，Jev 将意图识别与任务关联分开。
- 自动消息和帮助成为独立内置插件。业务用 `on_route` 声明局部 Matcher，支持原生多轮注入、任务控制与显式确认。
- 修复清理时误删有效租约、待投递记录丢失关联轮次，以及恢复查询过早截断候选的问题。
- 不保留旧配置和命令兼容层。升级前请阅读[部署说明](docs/operations.md)。

## [0.2.0] - 2026-12-15

- 复用 NoneBot 入口已解析的命令状态，宿主直调和恢复时按需补齐。附件只在构造输入视图时扫描一次，空白消息和仅含提及的消息不会消耗待确认输入。
- `on_route` 提供显式参数、类型标记和 `command_matcher`。原生命令构造失败撤销本次声明与前缀，允许修正后重试。Matcher 的声明、注册和执行分开维护，包顶层导入不变。
- 修复 `skip()` 后遗留暂存回复、全部跳过误切任务、嵌套依赖无法读取上轮附件，以及恢复缺附件任务时规则清理失败仍改变任务归属的问题。
- 及早拒绝不支持的原生等待接口、错误的补参字段和无法接收的附件请求。详见[接入边界](docs/integration.md#on_route-支持哪些-matcher-能力)。
- 本地和 CI 统一使用 Black 120 列，Ruff 负责检查。

- **行为变更**：默认亲和策略从 `none` 改为 `prefer`；文本补参参与语义判断，清晰的新需求默认自动切换，显式 `sticky` 仍强绑定。可启用 `STRATEGY_ROUTER_CONFIRM_SWITCH`。
- 增加同会话中断恢复、无说明附件回填、多候选澄清及历史外发开关。旧数据没有分享标记，不自动外发原文。无需修改数据库表结构。
- Provider 输入以 `action` 表达 `new`、`continue`、`resume`，增加 `RouteTurn` 和上下文字段，保持 `decide()` 与 `RouteDecision` 不变。第三方实现需检查新契约。详见 [升级说明](docs/operations.md#多轮路由升级)。

## [0.1.3] - 2026-12-14

- 按入口模式导入响应器模块，移除 `messages.setup()` 和 `commands.setup()`。消息与管理命令直接使用 `plugin_config` 中的优先级。
- 将 Alconna 命令语法与监听入口分开。`api_only` 模式下，显式解析管理命令不会注册全局 Matcher。
- 路由和调度器复用同一份运行时配置。新增启动检查，验证各模式下的响应器数量与自定义优先级。
- 从 `v0.1.2` 升级无需更改公开业务接口、配置或数据库结构。

## [0.1.2] - 2026-12-14

- 插件加载时直接注册 NoneBot 生命周期钩子；新增可运行的离线 Provider、原生消息、快捷命令和文件补参示例。
- 注册前拒绝重复命令与别名；直接调用和恢复确认时补齐原生命令依赖状态。
- 修复规则释放资源失败后仍保留确认的问题；提交失败时释放本轮新暂存的原始消息。
- 路由支持原生规则、权限、初始状态和处理器列表；可选 `cmd` 直接注册原生命令，不送模型或更改对话任务。
- 入口使用 UniPerm 的用户与场景上下文。移除旧平台专用持久化配置名，请迁移到 `STRATEGY_ROUTER_PERSIST_EVENTS`。
- 使用 NoneBot 的 INFO、WARNING 和 ERROR 输出路由运行日志，不记录消息正文和异常原文。
- `on_route()` 支持 NoneBot 依赖注入、多个处理器和 `finish()`。普通业务可以不返回结果，原有 `RouteResult` 多轮写法继续可用。每轮最多一条托管回复。
- 确认选路后向业务注入原始事件。持久化恢复不再猜测旧事件的平台，缺少适配器或事件模型标识的旧快照不可恢复。

## [0.1.1] - 2026-12-14

- 改用 Alconna 的 `Option`、`Args` 和 `assign` 声明和分派六个管理操作，移除通用参数解析器。现有命令和 `dispatch(command=True)` 保持兼容。
- 命令帮助根据声明生成，跟随宿主中英文设置；阻止一条消息执行多个管理操作，重复操作和带附件的管理命令也会拒绝。
- 将查询、取消和任务恢复集中到 `TaskService`，保留权限复核、去重和会话队列。无需新增配置或数据库迁移。

## [0.1.0] - 2026-12-14

首个 GitHub 发行版。默认关闭，面向只读业务和受控试点。

- 使用 `on_route()` 声明能力，业务 Handler 接收原生消息。普通消息自动选路，管理命令由 Alconna 处理。
- OpenAI Responses 和 TypeSafe Jev 共用 Provider 接口与配置，支持第三方 Provider 和本地规则。
- 支持粘性任务、追问补参、换题、暂停恢复、取消和确认清理，提供中文及英文文案。
- 通过 UniPerm 检查权限，按会话排队并去重；支持可选的事件快照、有序回复和重启恢复。回执不明时不自动重发。

安装前请阅读[部署与迁移说明](docs/operations.md)。UniPerm 固定至 v0.2.0 对应的 Git 提交，安装需要 Git。

[0.1.1]: https://github.com/jhupo/nonebot-plugin-strategy-router/releases/tag/v0.1.1
[0.1.0]: https://github.com/jhupo/nonebot-plugin-strategy-router/releases/tag/v0.1.0
