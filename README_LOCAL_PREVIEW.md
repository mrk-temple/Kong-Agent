# Kong Local Preview 0.0.0

这是 Kong 的浏览器、命令行和 Textual 本地预览，共用 Python Runtime `0.5.0rc2` 与独立 Memory Core。

PowerShell 启动：

```powershell
.\scripts\start-local-preview.ps1
```

Python 3.12+ 与 uv 必需；首次安装需要网络。内置前端无需单独开发服务。按 Ctrl+C 停止；TUI 用 Ctrl+Q 退出。

其他入口：

```powershell
.\scripts\start-local-preview.ps1 -Action chat
.\scripts\start-local-preview.ps1 -Action tui
.\scripts\start-local-preview.ps1 -Action memory
```

模型设置、保存授权、运行恢复和同服务连接方式见 [README](README.md)、[用户指南](USER_GUIDE.md) 和 [记忆指南](MEMORY_GUIDE.md)。当前发布状态与已知限制见 [版本说明](RELEASE_NOTES.md)。

本地后续开发增加三条流程（尚未发布）：

执行框架已改为 LangGraph，所有入口共享同一图。AUTO 任务可直接发送目标；准确文本与 CSV 模板为可选验收。自动任务保留最终文件读回、JSON 格式检查和真实证据绑定，完成状态为 `task_completed`；显式验收通过仍为 `task_accepted`。旧快照保留原有验收范围与恢复规则，不自动放宽。

- 计划中的 `requirements` 随精确修订一起审批。工具、操作、目标参数及当前文件版本必须匹配；最终读回复用 `required_reads` 和 readback 核验。一个回执不能兑现两个严格步骤。无结构化要求的步骤只表示模型报告完成，任务显示“产物已验收，计划过程待审阅”；旧快照保持 `legacy`，不会升级成已核验。
- GUI 选择“请求保存记忆”，发送要保存的内容，再审阅保存卡片并确认。TUI 选择同名意图，Ctrl+S 审阅。只有 Core 成功回执给出保存成功、记录编号和修订；部分完成只恢复加入记忆瓶，未知结果先检查回执。聊天中的保存承诺本身不写入 Core；默认 capture 仍关闭。
- GUI/TUI 选择“CSV 行数汇总 → JSON”模板，指定工作区内已有 CSV 与 JSON 输出路径即可，无需预写准确答案。宿主验证源文件不变、实际读取、仅含整数 `row_count` 的 JSON、复算数据行数和最终读回。只验收此模板声明的行数任务；开放式内容质量需另外审阅。

CUI 使用同一个应用服务，例如（用合成或明确选定的数据目录）：

```powershell
kong local run --data-root E:\Projects\my-kong-data --intent task --csv-source input.csv --csv-output summary.json --text "汇总 CSV 数据行数"
kong local run --data-root E:\Projects\my-kong-data --intent chat --memory-save "以后用简短中文回答" --text "准备一张保存卡片"
kong local status --data-root E:\Projects\my-kong-data --run-id <运行编号>
kong local confirm-memory --data-root E:\Projects\my-kong-data --run-id <运行编号> --approved-digest <审阅后采用的摘要>
```

CSV 位于数据目录的 `workspace` 子目录。交互 CUI 的 `/save-request 内容` 与 `/confirm-save 摘要` 也经过相同的保存审批。保存请求的草稿和操作回执保留在应用审计中；记忆遗忘不删除这些历史副本。界面展示的保存状态受宿主约束，模型自然语言是否避免误报仍需另外授权的真实模型验证。


2026-11-07 本地可用性修复：

- 对话中可查看逐轮运行事件、等待时间、流式接收进度、工具参数与返回结果；模型错误给出设置和重试入口。修改设置后恢复任务会使用新配置。
- SVG 答复支持预览、下载和复制；代码原文由已读回核验的工作区文件交付，避免模型在最终回复中重画另一版。
- DeepSeek 普通任务可在模型设置中选择“采用快速执行设置”并保存。本次真实验收使用原有 API Key、deepseek-flash、关闭思考、32768 输出 token、180 秒超时和流式响应。

真实鹈鹕任务的运行、失败中间结果、产物和截图见本地 [验收记录](docs/acceptance/pelican-20261107/REPORT.md)。离线回归不替代真实模型验收。

当前 WebUI 仍只接通文件、历史与 skill 工具；终端、进程、浏览器和 MCP 执行尚未接入此入口，不能据此宣称真实工程工作流已完成验证。


2026-11-07 密钥文件与通用 Agent 配置：已支持带 DeepSeek/MiMo 标签的 `--api-file`、`--api-provider` 及 TOML/GUI 保存的文件引用。默认 DeepSeek 示例为开启思考、Low、65536 输出、1048576 上下文、300 秒与流式；快速档关闭思考，深度档另选。此前鹈鹕的关闭思考设置是快速任务实跑记录。当前说明与实际设置截图见 [DeepSeek 配置与 harness 对照](docs/configuration/deepseek-20261107/README.md)。
