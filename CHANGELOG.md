# 更新记录

## [0.1.0] - 2026-12-14

首个 GitHub 发行版。默认关闭，面向只读业务和受控试点。

- 使用 `on_route()` 声明能力，业务 Handler 接收原生消息。普通消息自动选路，管理命令由 Alconna 处理。
- OpenAI Responses 和 TypeSafe Jev 共用 Provider 接口与配置，支持第三方 Provider 和本地规则。
- 支持粘性任务、追问补参、换题、暂停恢复、取消和确认清理，提供中文及英文文案。
- 通过 UniPerm 检查权限，按会话排队并去重；支持可选的事件快照、有序回复和重启恢复。回执不明时不自动重发。

安装前请阅读[部署与迁移说明](docs/operations.md)。UniPerm 固定至 v0.2.0 对应的 Git 提交，安装需要 Git。

[0.1.0]: https://github.com/jhupo/nonebot-plugin-strategy-router/releases/tag/v0.1.0
