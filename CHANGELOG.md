# 更新日志

所有版本更新遵循 [语义化版本控制](https://semver.org/lang/zh-CN/) 规范。同一版本内多次修改更新既有条目为最终形态，不追加过程记录。

## [1.0.1] - 2026-12-12

- 声明类属性 `min_sdk_version = "2.10.0"`：ErisPulse 低于该版本时加载期报错并跳过本模块。
- 审计确认所用 SDK API（adapter.middleware、storage.Table、wait_reply、command 事件）均在 2.10.0 存在，地板定稿 2.10.0。
