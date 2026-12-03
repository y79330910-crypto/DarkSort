# DarkSort 设计规范

## 现有设计语言

- DarkSort 是 Windows 上的 DD1 Mod 方案工作台，使用 PySide6 Qt Widgets。顶部是菜单和常用操作，中部从左到右为 Mod 详情、可用 Mod、计划顺序、工作区。四栏可折叠并调整宽度，下方保留工作台工具区和状态反馈。布局以源码为准。[工作台布局](src/darksort/ui/workbench.py)
- 样式集中于 `ui/theme.py`，使用 Qt Fusion、`QPalette` 和 QSS。默认夜幕蓝，另有铁炉、余烬、寒霜深色、羊皮纸浅色、洛天依和暗黑地牢。用现有 `surface`、`inset`、`border`、`text`、`accent`、`selection` 保持层级。强调色主要标示选中焦点、可操作处和落点。警告、错误和存档操作沿用各自的语义色。
- 延续 Segoe UI 与 Microsoft YaHei UI，正文基准为 12 px，面板标题为 14 px。面板使用细边框与 10 px 圆角，常规按钮使用 6 px 圆角。紧凑列表优先保证名称、顺序和状态可读，图标沿用现有线条样式。状态提示兼顾文字或图标和颜色。[主题定义](src/darksort/ui/theme.py)

## 洛天依主题

从「视图 → 界面主题」选择「洛天依」。外观面板支持即时预览，确认后将 `tianyi` 写入现有主题设置。共用调色板由 [主题注册](src/darksort/ui/theme.py) 应用，洛天依的 QSS、几何造型与插画渲染在 [主题模块](src/darksort/ui/tianyi.py)。

八字髻的轮廓用于品牌角标、工具条刻纹和空封面。耳麦、谱轨和推子分别用在详情、可用 Mod 和工作区，切角参考 V4 耳麦与服装的斜边。把碧玉画成菱形，用来标记选中行与插入位置。蓝白玻璃质感集中在外框、标题与工具条，五线谱和弧线留在操作之间的空隙。可回看工作区内的天依蓝与玻璃主题原型。 [Vsinger 虚拟歌手设定](https://vsinger.com/vsinger) · [Vsinger 八字髻设定](https://vsinger.com/news/46)

计划栏用深蓝标题与两像素天依蓝底边，和可用库的浅蓝标题分开。列表保留原有行高、字段和省略规则，用细线与间隔色带区分相邻行。参考游戏 HUD 对可折叠区域的处理，以及 Ableton Live 用短标签和明确图形呈现轨道状态的方式。 [FFXIV HUD 指南](https://na.finalfantasyxiv.com/uiguide/know/know-hud/hud-layout.html) · [Ableton Live Session View](https://www.ableton.com/en/manual/session-view/)

| 角色 | 颜色或尺寸 | 应用 |
| --- | --- | --- |
| 品牌 | 天依蓝 `#66CCFF` | 工具条主动作、标题底边和发饰 |
| 画布 | `#DEEEF8`、`#F8FCFF`、`#E9F4FB` | 背景、列表、输入和信息卡 |
| 深色栏 | `#133652` | 菜单、计划标题和状态栏 |
| 正文、次要信息 | `#173651`、`#395C76`、`#526F87` | 名称、提示、列头与占位文字 |
| 交互 | 深天依蓝 `#096292`、冰蓝选区 `#CDEBFC` | 焦点、选中和拖放。小字使用深蓝 |
| 碧玉、警告、错误 | `#368973`、`#86590A`、`#A4233B` | 主题饰件与已保存反馈、警告、需处理。应用到存档沿用金色，联锁沿用紫色 |
| 字体 | Segoe UI、微软雅黑 UI，12 px 正文。Segoe UI Variable Display，14 px 面板标题。Consolas，11–12 px 数字 | 维持列表密度，计划序号和数量对齐 |
| 造型 | 7 px 面板圆角、4 px 常用按钮圆角、4–9 px 切角 | 工具区、封面框、分组、选区、拖放 |

列表选中用蓝色切角板与菱形，键盘焦点叠加虚线。按钮以独立的底色或边框表达悬停、按下、禁用和焦点。问题筛选保留图标和计数，排序弹窗使用原生复选框和对勾。角色半身线稿贴齐关联列表底边，按空白区域的宽高等比缩放。空间不足或切到其他工作区标签时，标题显示八字髻徽记。鼠标操作直接传给列表。

拖放线和音符落位槽即时出现。成功落位后，边框以 155 ms 的 OutCubic 就地淡出。实际保存方案后，状态栏的勾号短暂提亮 145 ms。连续触发覆盖上一轮效果，预览切换时结束正在绘制的反馈。Qt 禁用控件动效或 Windows 关闭动画时，保留静态选区、插入线和保存勾号。

半身线稿以项目中的洛天依 V4 公式服图为造型依据，保留低而细的八字髻、单侧耳麦、立领、领口玉饰、长领带和腰间中国结。内置 ImageGen 绘制蓝灰铅笔线，保留透明底，随程序离线打包。 [半身线稿](src/darksort/assets/tianyi-portrait.png)

<details>
<summary>半身线稿定稿提示词</summary>

```text
Re-ink this existing waist-up Luo Tianyi V4 sketch as a smooth, bold-but-elegant, almost monochrome character line illustration for small-scale reproduction, on fully transparent alpha. Image 1 is the composition and outline to preserve; image 2 is the definitive original V4 identity/outfit reference. Target display size is only 95 by 95 pixels. At that size the silhouette, two small low figure-eight hair loops with pointed blue tie in outline, eyes, single round earpiece, narrow stand collar, throat jade diamond, long vertical tie, waist Chinese knot, cuff gesture and flowing side strands must still read clearly. Keep the head-to-torso proportions, waist-up extent, exact pose and conserved outfit details. Re-ink the surrounding silhouette with clean continuous fully opaque slate-blue strokes (#315470), outer strokes visibly about 8–11 pixels thick relative to a 1200-pixel image, inner lines visibly about 4–6 pixels thick. Keep carefully varied line weight and lightly tapered ends for a hand-drawn pencil-sketch feel. Use fewer interior strands and a few simple hatch strokes placed deliberately. Remove speckled graphite noise, broken halftone marks, texture and double tracing. No gradients, no fills except small solid strokes in eyes, no shading, no floor, no background or paper tint, no text. The center of the face, gaps between strands, and unmarked regions in clothing must be clear transparent pixels. Center the waist-up figure in a square with slight margin and make sure the complete tips of the two loops, waist and top pleated skirt are visible. The finished piece should read as a calm, refined editorial line drawing, clean enough to print small on a product interface.
```

</details>

## 暗黑地牢主题

从「视图 → 界面主题」选择「暗黑地牢」。即时预览、撤销预览、持久化和启动加载沿用主题注册机制，设置键为 `dungeon`。配色以《暗黑地牢》一代战斗画面的重墨与骨白为基准，用朱红标出动作和状态。四栏可折叠、分隔条可调整，保留现有的行高、排序字段和键盘入口。 [原版战斗画面](https://store.steampowered.com/app/262060/darkest_dungeon/) · [Red Hook 美术演讲](https://gdcvault.com/play/1023082/A-Torch-in-the-Dark) · [Blender 编辑区域](https://docs.blender.org/manual/en/latest/interface/window_system/areas.html)

| 角色 | 颜色或尺寸 | 应用 |
| --- | --- | --- |
| 重墨、炭黑 | `#080909`、`#111212`、`#090A0A` | 外层画布、内容面与凹槽 |
| 骨白、灰白 | `#EEE8DA`、`#C4C3B8`、`#A1A498` | 正文、辅助信息、占位与列头 |
| 朱红 | `#DF6351`、`#812A24`、`#421E1C` | 主动作、需处理状态、计划栏刻线、切角选区、拖放标记 |
| 浅骨色 | `#D8C9AB` | 键盘焦点、火把与已保存勾号 |
| 火光 | 暗朱红至浅金 | 火焰、双侧光度刻度和工作台反光 |
| 警告与标记 | 琥珀警告、浅红错误、紫色联锁、蓝绿关系线 | 搭配图标和文字，保留操作含义 |
| 字体 | 12 px Segoe UI 和微软雅黑 UI，15 px Georgia 标题，11–12 px Consolas 数字 | 保留桌面列表密度，突出标题和顺序 |
| 造型 | 直边控件、偏斜切角、细边框与干墨刻痕 | 工具区、分组、封面框、选区、插入槽 |

工具条中央用断续的刻线、直柄火炬和火光呼应一代战斗界面。左右光度条从火炬向外同步点亮，满亮时各显示四格。单击升亮一格，按住 Shift 单击降暗一格，键盘聚焦时也可按空格或 Shift + 空格。悬停提示显示当前百分比和手势。

光度分为 0% 到 100% 五档，默认点亮第一档（25%），光度保存在当前窗口。亮档的火焰变高，火星增多，暖光从火炬向工作台四周减弱。暗档逐步收去暖光，画面边缘转为冷黑。熄灭时火炬留下一缕灰烟，正文和状态保留可读对比。 [主题模块](src/darksort/ui/dungeon.py) · [原版光度条](https://darkestdungeon.wiki.gg/wiki/Light_meter)

书册、补给箱、路径和拱门用于四栏标题。选区用朱红切角与凿口，键盘焦点叠加浅骨色虚线。菜单、按钮和输入仍提供悬停、按下、焦点与禁用反馈。

| 从左到右 | 四人组 | 半身像特征 |
| --- | --- | --- |
| Mod 详情 | 二当家 | 削瘦侧脸、朱红围巾、翻领 |
| 可用 Mod | 盗墓贼 | 压眼宽檐帽、领巾、墓钥 |
| 计划顺序 | 麻风国王 | 深眼窝长面具、纵褶裹布、胸甲与竖持的断剑 |
| 工作区关联页 | 瘟疫医生 | 尖兜帽、鸟嘴面具、圆镜片与药瓶 |

同人作品里以黑色眼窝和外轮廓区分角色的处理用于确定画法。四张半身像以干墨、飞白和排线重新绘制，随内容区等比贴底。列表项盖住图案时压低线稿对比，过渡到空闲区时逐渐显出。线稿绘制在文字、选区和按钮后方。二当家和麻风国王按盗墓贼的显示比例放大，人物五官与胸肩在工作台中更易辨认。 [Dismas 同人作品](https://www.newgrounds.com/art/view/rhysers3000/darkest-dungeon-dismas) · [盗墓贼同人作品](https://x.com/biggiefrank917/status/1104595431336554496)

拖动时即时显示朱红插入线和火把图标。落位后边框以 165 ms 的 OutCubic 就地淡出。成功保存方案后，状态栏勾号短暂提亮 145 ms。Qt 或 Windows 关闭动画时，静态插入线与保存勾号仍然可见。

麻风国王依据用户提供的参考图重绘，保留面具的长鼻梁与深眼窝、头巾的纵褶和身侧竖持的断剑。半身像用骨灰色轮廓、干笔飞白和短排线表现布褶与胸甲，面具边缘保留少量旧铜色。计划栏放大面具、胸肩和持剑手的取景，线稿下缘渐隐。

线稿由内置 ImageGen 绘制。麻风国王使用独立插画，其余三人从图集中取图。程序使用滤色将墨黑底融入面板，图片随程序离线打包。 [麻风国王半身线稿](src/darksort/assets/dungeon-king.png) · [四人组原始图集](src/darksort/assets/dungeon-party.png)

<details>
<summary>麻风国王线稿提示词</summary>

```text
Create one new square, waist-up ink-line portrait for the Leper King background slot of a gothic desktop theme. Image 1 is the user's visual reference for the character's long face mask, proportions, shroud and upright broken sword. Image 2 is the existing companion portrait atlas, used only for the dry ink medium and scale. Redraw the linework independently. Output a single individual portrait.

Keep the reference's tall, lean face silhouette beneath the long draped cloth. A horizontal linen wrap is visible across his forehead. Give the aged mask a near-straight brow, two very dark deep-set eye cavities with small thin curved lid highlights, a long angular nose, and a thin lower mouth break. A few small dents and rivet dots define its aged edge. Keep those dark eye shadows and the particular narrow downward shape of the reference, using a few warm-gray outlines rather than solid painted gold. His head is turned just slightly toward the viewer's left. Show the hood's long vertical folds, layered neck wraps, broad anatomical chestplate and a few well-chosen ridges. Preserve the reference's stance with the visibly chipped broad sword held upright beside his head on the viewer's right. Give the blade a clear ragged broken edge and one coherent crossguard, grip and wrapped hand. The gauntlet grips the handle beneath the guard, with his other arm hanging quietly. The crown of the hood, sword tip and waist stay fully inside the frame, surrounded by small black margins. Fade the waist into broken ink strokes.

Use a Chinese ink drawing treatment with articulated contour lines, dry brush taper, a few flying-white breaks, and sparse directional hatching. The canvas and most dark areas are completely black #000000, with linework in fogged bone ivory #C9C2B2 and ash #77756D, plus just a trace of desaturated old bronze on the mask rim. Major contours around the mask, cloth folds and sword are clear even at 180 px. Almost all the volume should be suggested by fine lines and bare black negative space. No painted gold blocks, heavy filled woodcut slabs, realistic shading, sepiatone, colored background, scenery, text, props other than his sword, surrounding frame, or halo. Quiet stern expression, sober black-ink line art, one complete half-body silhouette.
```

</details>

<details>
<summary>四人组原始图集生成提示词</summary>

```text
Original gothic role-playing FAN-INSPIRED INK ILLUSTRATION studies, one square production atlas with exactly FOUR distinct waist-up character portraits, one in each equal quadrant, on uniform completely solid PURE BLACK #000000. This matte black field is intentional for Screen blending in a dark desktop app. The atlas is a single image, no grid lines, no frame, no text. Each entire head and torso in its quadrant with generous blank safety margins, a wide empty pure-black central cross gutter, and an independent tapered brush ending at the waist. Make four recognizable visual archetypes through distinct silhouettes, silhouettes heavily angular and deliberately stylized. These are new waist-up character designs and new poses, use familiar historical archetype motifs, no tracing or replication of any supplied art, game sprite, or existing exact outfit.
Upper-left (road bandit): weathered agile short-haired man, angular long nose, irritated brows and large dead-black eye shadow like a gothic comic, long dusty scarlet neck scarf pulled across his mouth and folded down in asymmetric loose ends, high rough coat lapels, gloves. His original pose is turned slightly aside and one hand tugs at the scarf, no gun pointed, no action. All except that tiny deep vermilion fabric stripe mostly bone-white lines and black.
Upper-right (graverobber): unmistakably female slim sharp-featured grinning rogue with light shoulder-length hair, extremely wide slanted brim of an old high-crowned mortuary hat covering the eyes in a single black shape, a stitched crooked hatband, a cravat and structured old coat with angular shoulders, a simple tomb key held down beside her ribs. Her body curves subtly to the opposite side of the bandit, hat is the biggest silhouette.
Lower-left (the exiled king): older very broad shoulders, upright and solemn, a low close fabric hood and cloth wrapping his head and forearms, a battered bone-white sculpted ceremonial whole-face mask with narrow hollow dark eyes and a different geometric divided cheek guard, simple dark heavy cuirass and layered cloak. One bandaged hand resting inward over a worn sword pommel close to his waist. Faceless, dignified, no jeweled crown or bare skin on the face.
Lower-right (alchemist plague doctor): slim scholar with triangular pointed tapered shoulder hood, long downturned pointed historical bird mask with two round dark lens rims and narrow stitching, asymmetrical layered sleeves and leather straps, raising a small old medicinal vial at chest height in a natural original pose. Make the elongated, downward-pointing beak clear in side profile, alone changes the shape more than any other head. No large green smoke.
Style: gothic hand-drawn comic character portraits with Chinese ink-brush textures, high contrast not photoreal. Flat pitch-black masses and focused brush contours in warm near-bone-white #D9D4C4 with a few cool grey #808783 thin hatch lines. Knife-sharp angular brush marks, few restrained paper-white lines to show face, hat, mask and lapel planes. Treat 75% of the image as pure black with no chalk-gray or sepia fills. Use large ink areas separated by crisp bright contour lines, sparse purposeful dry shading, no gradients or background shapes. The four must be immediately distinguishable even in a tiny square contact sheet. Draw all 4 in one cohesive high-quality imaginative fan-comic style, with distinct faces and silhouettes. No existing asset reproduction. No writing, logo, border, grids, scenery, halos, gore or violence.
```

</details>

## 后续动效

- 只在有助于确认动作、理解结果或看清变化位置时增加动效。键盘操作、搜索、列表选中、滚动和拖拽落点即时反馈。动画期间输入、焦点与状态更新照常进行。
- 新增局部状态过渡从 **100–160 ms** 起试，偶发面板或提示出现从 **150–220 ms** 起试。常规过渡尽量在 **250 ms** 内完成。进入或强调优先 `QEasingCurve.OutCubic`，退出可更短。反向或连续触发从当前显示值接续。现有联锁提示为 520 ms 的局部淡出，本页时长用于后续新增动效。
- 拖拽沿用 `ui/mod_list.py` 的原生 `QDrag`、落点线、目标高亮、联锁边界吸附和边缘滚动。反馈跟随指针与实际合法位置，松手时按同一边界提交。取消、离开或完成后立即清理临时反馈和滚动，保留选区、滚动锚点、过滤顺序与撤销语义。
- 三个拖拽区域都用原生整行拖影，拿起时只绘制一次，多选显示项数。计划和分组内的调序实时展示完整空位，相关行在 **145 ms OutCubic** 内滑开。拖放使用同一套投影决定预览和提交位置。长批量移动用插入线保留可见上下文。加入或新建分组、移出计划保持明确的目标标签。松手时立即提交，结果行以短促的贴合和淡出提示到位。拖出或取消会恢复原顺序，仍可见的来源行可用 **130 ms OutCubic** 收回淡出。
- 优先用 Qt 自带的 `QVariantAnimation` 或 `QPropertyAnimation` 和局部重绘。动画帧内避免全局 QSS 更新、逐行布局或阻塞 Qt 主线程。沿用现有 `SH_Widget_Animation_Duration` 判断，并核对 Windows 的减少动态效果设置在实际运行中的表现。关闭动效时直接呈现最终状态，保留边框、图标或文字反馈。

## 验收

用现有 `tests/test_ui.py` 回归拖放、联锁、多选、筛选、撤销和主题切换。在 Windows 窗口检查浅色与代表性深色主题、125%/150% 缩放、长列表、快速连续输入和取消拖拽。若反馈掉帧，先量测主线程、布局和重绘开销。离屏测试用于确认交互逻辑，实际帧表现以桌面窗口为准。

[项目级设计 Skills 与来源审查](.agents/skills/SOURCES.md)
