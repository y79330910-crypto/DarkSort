---
name: animation-performance
description: 排查 DarkSort 的 Qt Widgets 动效卡顿和输入延迟，测量事件循环、拖拽更新、局部绘制与布局成本。
---

# DarkSort 动效性能

基于 Emil Kowalski 的 `animation-performance`，为 Qt Widgets 改写。先读项目根目录的 `DESIGN.md`。

1. 用代表性数据复现。记录列表规模、窗口尺寸与缩放、是否在后台扫描，以及复现的动作。对比静置、拖动、边缘滚动及快速反复触发。
2. 沿 `dragMoveEvent`、定时器、`paintEvent` 或委托绘制找到开销来源。用现有测试、`QElapsedTimer` 或 Python 标准库分析器按需量测事件、绘制和布局开销。60 Hz 的一帧约 16.7 ms，这是整帧预算。
3. 先消除多余工作。落点或高亮值相同就复用当前状态。能局部更新时，用 `viewport().update(QRect)` 合并旧区域和新区域的重绘。把不随帧变化的计算放回数据变更路径。避免在每帧设置全局 QSS、重建列表、触发布局或做文件 I/O。
4. 用相同条件复测并核对结果。保持拖放判定、联锁、业务更新、滚动和键盘的正确性。报告可重复的指标及测试条件，把离屏数据和实际 Windows 帧表现分别写清楚。
