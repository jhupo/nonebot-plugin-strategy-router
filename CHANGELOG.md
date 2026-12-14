# 更新记录

## 未发布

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
