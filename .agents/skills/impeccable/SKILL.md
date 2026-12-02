---
name: impeccable
description: 以 Impeccable 的 critique、audit、polish、animate 和 optimize 方法审视 DarkSort 的 Qt 桌面界面。用于现有工作台的视觉、状态和交互验收。
---

# Impeccable · DarkSort

这是 Impeccable 的 DarkSort 纯文档改写。先读项目根目录的 `DESIGN.md`，用本地 Qt 源码、真实数据对应的状态、窗口截图或现有测试作为依据。本技能的检查可离线完成。

- **critique**。沿「查找 Mod → 调整计划 → 查看影响 → 保存」走一遍。检查第一眼能否找到当前任务，内容分组是否清晰，警告、冲突与已保存状态是否易区分。根据对任务的影响排序。
- **audit**。检查键盘导航和可见焦点、文本标签、状态区分、明暗主题对比、高 DPI、窄窗口、长中英文名称，以及空、缺失、禁用和错误状态。分别标明源码发现、实机观察和待复现项。
- **polish**。先处理影响操作和理解的缺陷，再检查布局对齐、控件状态、字体层级与图标一致性。对照相邻组件和现有主题角色。只有用户授权改动时才编辑，沿用当前布局和操作路径。
- **animate / optimize**。分别用项目内的 [animate](../animate/SKILL.md)、[animation-performance](../animation-performance/SKILL.md) 检查局部 Qt 动效及性能。审查现有差异时用 [review-animations](../review-animations/SKILL.md)。

汇报优先给可定位的具体问题、用户影响和依据，然后给最小修法。Windows Qt 窗口是视觉与交互验收依据。使用本地源码、Qt 测试和窗口检查完成流程。
