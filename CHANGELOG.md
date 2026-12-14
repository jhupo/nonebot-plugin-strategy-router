# 更新记录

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
