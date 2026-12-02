# DarkSort 设计 Skills 来源与安装审查

这里的六项均为面向 DarkSort 的纯文档改写，保留原技能名。原文依赖 Web 或移动平台的操作已改用 Qt Widgets 对应流程。项目目录 `.agents/skills/` 由 Codex 按仓库范围发现。

| 本地技能 | 上游依据 | 安装前检查 |
| --- | --- | --- |
| `animate`、`gestures`、`review-animations`、`animation-performance`、`emil-design-eng` | 同名技能及其相关 `RECIPES.md`、`STANDARDS.md`。 [emilkowalski/skills 固定提交](https://github.com/emilkowalski/skills/tree/cdc447ac47ade70daa931b5134a56f9ba0b26e95) | 检查了完整文件树、候选文档和插件清单。候选目录只有 Markdown，无可执行脚本、依赖清单或 Hook。文档有 Web 库建议和外部参考链接。安装使用本地文本，避开 README 推荐的 npm 安装器。 |
| `impeccable` | `critique`、`audit`、`polish`、`animate`、`optimize` 的可迁移检查方法。 [pbakaus/impeccable 固定提交](https://github.com/pbakaus/impeccable/tree/b5394650b94dbf5e6d03baa8765070bff6aa8d86) | 核对了技能入口、Windows 和 POSIX 启动器、包清单、安装入口、Hook 配置和网络相关源码。npm 入口依赖 Node，可选装平台引擎包。技能启动器可从 GitHub Releases 下载并执行引擎。Codex 示例注册 `PostToolUse` 和 `Stop` Hook。上游遥测可联系 `impeccable.style`，涉及设计目录、选择事件和更新检查。Web 检测及浏览器 Live 工具不适用于 Qt Widgets，上游原生审查面向移动框架。 |

用于安装的第三方资料来自上述固定 GitHub 提交。审查与安装期间均未运行上游脚本、安装器、Hook 或引擎。项目内实际安装的内容只有 Markdown 与许可证文本，不含遥测、自动更新、Hook、网络调用、代理配置或运行时依赖。

保留上游的 [MIT 许可证](LICENSE.emilkowalski.txt)、[Apache 2.0 许可证](LICENSE.impeccable.txt)及 [Impeccable 第三方声明](NOTICE.impeccable.md)。
