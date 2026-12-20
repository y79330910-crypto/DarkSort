# 英雄档案馆兼容性与许可证

## 本机验证

在 Windows 上从 Steam 库只读读取原版与工坊资源。验证脚本在 550×500 画布采样 24 帧，检查实际帧差、网格变形开关、透明轮廓和采样期间源文件的大小与修改时间。

| 资源 | 主要验证项 |
| --- | --- |
| 原版十字军 `idle` | 49 根骨骼，旋转图集区、骨骼变换、贝塞尔关键帧 |
| 原版修女 `combat` | 权重网格、变形关键帧 |
| 契术师 Orca（工坊 2869512638）`idle`、`combat` | 252/261 根骨骼、密集网格、变形关键帧，战斗文件中的 9 个片段 |
| 修女替换皮肤（工坊 3129401071）`idle` | 共享动画文件配皮肤目录 PNG，125 根骨骼、贴图和透明度 |

OpenGL 路径的中位采样和绘制耗时为 2.0–14.3 毫秒。实际渲染得到 16–24 张不同帧，部分动画使用停帧。两条绘制路径的首帧透明轮廓交并比为 0.999–1.000。

真实样本的基础插槽顺序取自各自骨骼文件。检查的 1,705 份原版、DLC、怪物与样本 Mod 骨骼文件中，动态绘制顺序轨均为空。另用自制的双插槽样本验证了带负偏移的绘制顺序关键帧和半透明叠色。回归测试还覆盖裁切偏移、旋转贴图区、预乘 Alpha、三角形接缝、权重及非权重网格变形、IK、贝塞尔和阶梯插值。

0.22.0 的兼容性回归覆盖一种缺版本字段的旧导出（头部 02 20 00）、插槽混合模式和重复尾帧。缺版本字段仍需通过 2.1.27 的索引、数量、有限数值和文件结束检查。只合并从零开始、与已有关键帧同时间同值、以阶梯连接且不改变时长的骨骼重复尾段；其他时间倒退仍报错。资料名移除游戏内部颜色标记。

本轮 Windows 实测 80 个职业，79 个默认动作通过软件绘制与 OpenGL 首帧轮廓对照，1 个动作的匹配纹理全部透明，已验证退回非空静态头像并显示原因。此前无法读取的 10 个默认动作均通过了 24 帧抽查，包含苦修者 Elesis 替换。结果不代表所有皮肤和战斗技能都已验证。

固定样本只取对应工坊目录，不以保留同一 ID 的本地副本替代。可另传入方案 JSON 核对本机完整图鉴，该模式不要求安装固定样本。脚本不会导出游戏或工坊素材。

技能预览按本地职业的美术定义选择动作。十字军的「惩戒」读取到零时长的攻击姿势，契术师的「曙光枯潮」读取到约 1.30 秒的骨骼动作。技能详情显示源文件中的数值与触发条件，命中和抗性的最终结算由游戏计算。原版与方案对照保留可匹配的动作，资源页逐项显示骨骼、图集、PNG 和头像各自的来源。

```powershell
uv run python scripts/verify_hero_preview.py --require-gpu
uv run python scripts/verify_hero_preview.py --require-gpu --catalog-profile "路径/方案.json"
uv run pytest tests/test_spine_preview.py tests/test_hero_archive.py
```

## 读取范围

- 图鉴沿用 DarkSort 的游戏发现、Mod 扫描结果、方案身份匹配和清单。资源优先级取当前方案的顶部顺序。已安装 DLC 显示为内容来源。外观列表也可预览未启用的替换包。
- 支持游戏常见的共享 `anim` 与皮肤子目录 `anim`。从 `.skel` 的轨道与片段读取数据，由 Qt OpenGL 或 Qt 光栅绘制。特效文件仍由游戏场景控制，图鉴展示角色本体。
- 动画文件、图集、纹理和本地化资源均在本机解析。解析器限制文件、索引和纹理尺寸，读取资源时检查目录跳转。关闭预览会停止播放并释放当前骨骼和纹理。

## 参考项目与分发

- 插槽混合模式与合成规则：[Spine 插槽](https://esotericsoftware.com/spine-slots)、[Spine 数据结构](https://esotericsoftware.com/spine-api-reference#BlendMode)、[Qt QPainter 合成模式](https://doc.qt.io/qt-6/qpainter.html#CompositionMode-enum)。

- Red Hook 官方指南确认 DD1 的导出版本为 2.1.27，也说明了游戏的加载优先级。社区指南介绍离线查看与转换，用作格式和工作流参考。 [Red Hook 官方 Mod 指南](https://steamcommunity.com/sharedfiles/filedetails/?id=819597757) · [社区 SKEL 指南](https://steamcommunity.com/sharedfiles/filedetails/?id=2129596601)
- spineviewer-love 根目录采用 MIT，仓库另列 Esoteric Spine Runtimes、Qt、Live2D 与 FFmpeg 等组件及各自的条款。其构建包含 C++ 运行模块和 Qt 应用，集成整个查看器会带入额外运行环境与授权义务。 [项目许可证](https://github.com/yihkllo/spineviewer-love/blob/50267fafedd38830e25cbcf725e56d488336a755/LICENSE) · [第三方来源声明](https://github.com/yihkllo/spineviewer-love/blob/50267fafedd38830e25cbcf725e56d488336a755/docs/licenses/source-notices.txt) · [构建定义](https://github.com/yihkllo/spineviewer-love/blob/50267fafedd38830e25cbcf725e56d488336a755/CMakeLists.txt)
- SpineConverter2.1.27-to-3.8.75 的公开快照提供 Python 转换脚本，仓库和上游均未查到明确的再分发许可。 [转换器快照](https://github.com/e2718281689/SpineConverter2.1.27-to-3.8.75/tree/b54dff23d6e5f9b05cf585b023bd3e4fbea0c9d0) · [上游仓库](https://github.com/brachna/SpineConverter2.1.27)
- 旧版 Spine Runtime 许可证对二次开发有单独授权条件。现行条款也对集成、衍生产品和再分发作出约束。若需单独复查资产，可按 Esoteric 的说明使用对应版本的官方 Skeleton Viewer，本地 Java 独立运行。 [旧版运行库许可证](https://github.com/EsotericSoftware/spine-runtimes/blob/2.1.25/LICENSE) · [现行运行库许可证](https://esotericsoftware.com/spine-runtimes-license) · [官方 Skeleton Viewer](https://esotericsoftware.com/spine-skeleton-viewer)
- DarkSort 的实现以公开格式描述和本机导出文件为依据，独立解码和采样。分发沿用项目的 GPL-3.0 与原有 PySide6 依赖。游戏和 Mod 素材由本机安装提供。 [Spine 二进制格式](https://esotericsoftware.com/spine-binary-format) · [图集格式](https://esotericsoftware.com/spine-atlas-format)
