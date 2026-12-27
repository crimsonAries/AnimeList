# AnimeList v4.6

AnimeList 是一个面向 Bangumi 用户的 Windows 桌面番剧榜单与追番管理工具，基于 Python、pywebview 和本地归档数据构建。

从 [Releases](https://github.com/crimsonAries/AnimeList/releases) 下载完整包，解压后直接运行 `AnimeList_v4.exe`。完整包已包含本地榜单数据，无需首次下载归档。

## v4.6 更新

### 霓虹渐变磨砂界面

- 整体重构为「霓虹渐变 + 磨砂玻璃」视觉：深空蓝底色、蓝 / 紫 / 粉渐变光晕、半透明毛玻璃面板和细网格背景。
- 参考《女神异闻录 3 Reload》的界面语言：斜体粗标题、章节编号、色块分区、点阵与同心圆装饰。
- 统一图形系统：所有面板、卡片、按钮、标签、页签、分段控件、输入框、复选框、滑块、进度条、下拉框、Toast 与转场图层统一为「右上 + 左下」圆角，不再使用倾斜平行四边形与对角斜角。
- 强调色装饰严格限定为蓝 → 紫 → 粉渐变：列表左侧已看对勾使用蓝粉渐变底色与白色对勾，主按钮、进度条、选中态使用同一色条。
- 保留四种评级颜色原设定（高分黄、良好绿、及格白、低分红），评分与热度分级中的绿色不会被蓝粉色替换。
- 列表模式与矩阵模式均根据是否已看区分作品名颜色（未看正常色、已看弱化色），已看标志的颜色与边框跟随所在作品名颜色；列表模式使用全部 / 未看 / 已看、搜索或其他筛选隐藏部分作品时，保留作品在完整排序中的原始名次，不重新编号；名次范围筛选则按其他筛选后重新排出的序号生效。
- 去掉左上角字母 A 标志、副标题小字与版本号角标，仅保留 `ANIMELIST` 主标题与细圆角渐变条；搜索框左边缘与榜单列表左对齐。
- 所有文本输入框（含数据页用户名、筛选输入）使用统一文字颜色；搜索框文字单独使用较弱的 `muted` 色，不再突出。
- 标题栏移除 Bangumi 用户名输入框与同步按钮，用户名填写与同步入口统一保留在数据页的「同步用户数据」卡片。
- 修复左上角标题与过场斜体大字末尾被裁切的问题。
- 浅色模式拥有独立的浅色过场色层与浅色榜单 / 矩阵表头，不再沿用深色面板。
- 列表模式表头高度动态跟随上方横栏（筛选标签换行时自动等高），表头文字与分组标题同为 15px；分组展开箭头与已看对勾框统一为 25×24，箭头字号放大一倍；已看标志改为独立元素，四边边线完整且颜色跟随作品名；隐藏项目开启后显示的总集 / 短片 / 国产 / 欧美 / 里番等分类小标签与已看标签采用同一套透明底、描边跟随文字颜色的样式。
- 启动阶段窗口底色、页面底色与启动遮罩使用同一个主题纯色（深色 `#070a15` / 浅色 `#e9eefb`），待数据、各模块、字体与首帧绘制全部完成后一次性渐隐揭开为主题渐变界面，窗口出现后不再有颜色切换，浅色模式也不会先闪深色。
- 性能优化：四个主模块常驻挂载并预绘制，仅对发生数据变化的模块重绘；移除逐帧重算的 `backdrop-filter` 与导航图标动态 `filter`；过场标题改为纯色实心字，过场色层只做 GPU 位移/透明度动画。首次切换不再出现数百毫秒卡顿与长任务。
- 深色工作台与浅色工作台均重新调色，浅色主题采用冰蓝 / 樱粉的柔和渐变，不再是简单的灰白反色。
- 顶部导航、侧边栏、排行榜、矩阵、新番时间表、补番计划、数据面板、详情侧栏与弹层全部统一风格。

### 页面切换与交互动效

- 主模块切换加入分层圆角色块转场：蓝粉渐变色层与章节标题滑过工作区，旧页面滑出、新页面滑入，不再生硬闪切，也不使用斜切色带。
- 侧边栏新增滑动高亮块，激活项会随页面切换平滑移动。
- 排行榜切换榜单 / 列表矩阵 / 年份季度 / 筛选条件时，卡片、行与矩阵有独立的入场与淡入动效；列表容器禁止横向滚动，卡片、时间表列与计划卡片均改为缩放 + 淡入，避免动画期间闪现横向或纵向滚动条。
- 榜单分组展开、收起均有高度过渡；已看按钮有缩放反馈与行高亮，列表与矩阵中的已看标志同步跟随作品名颜色。
- 详情侧栏以宽度 + 滑入动画展开、收起；切换作品、切换标签、异步加载详情与履历均有过渡。
- 参考 4.4 详情面板，加入「六维面板」多边形 / 圆点从 50% 基线展开到实际值的动画，重新打开概览或切换标签返回时自动重播；六个圆点大小只按各自当前半径位置线性映射到 3px–6px，越靠外越大，不强制六个点占满两端；缩放过程与移动同步。「数据概览」六项数字直接显示最终值，不做滚动动画。
- 「历史趋势」折线图加入入场动画：基线淡入、折线从左到右描出、渐变面积随描线淡入、圆点按到达顺序依次弹出；仅在首次打开、切换作品或从其他标签切回概览时播放，标记 / 取消已看与切换百分位不会重播。
- 筛选与评级面板改为平滑折叠展开；搜索下拉、计划卡片、时间表列、删除卡片、Toast 提示均有动效。
- 主题切换使用渐变遮罩柔和过渡；固定总时长 160ms（遮罩淡入 60ms、遮罩下稳定 40ms、淡出 60ms），系统开启减少动态效果时直接切换。遮罩完全覆盖后才切换主题变量，期间临时冻结所有组件与伪元素的颜色 / 背景 / 边框过渡，再揭开遮罩，避免导航数量标签、筛选数量标签、数据页用户名输入框、详情关闭按钮及其他组件出现半过渡闪烁。
- 所有动画遵循系统的「减少动态效果」偏好（`prefers-reduced-motion`）。

## 功能

- 综合排名、评分排名、热度排名三张季度榜单
- 已看 / 追更 / 完成率统计
- 作品详情：简介、标签、制作人员、角色声优与人物履历（修复声优 / 角色履历加载失败：`career_va` 数据为 `[作品ID, 角色ID, 角色类型]` 三元组，旧版二元解包会抛出异常导致履历为空）
- 六维面板、历史趋势与评分 / 热度分级设置
- 新番时间表：按周展示、隐藏未看、更新时间编辑
- 补番计划：拖拽分组、推荐一部 / 十部
- 支持 Bangumi 用户追番状态同步
- 列表 / 矩阵视图、季度 / 年份模式、丰富的筛选与评级阈值

## 环境要求

- Windows 10 / 11 x64
- Microsoft Edge WebView2 Runtime
- Python 3.12（仅源码运行或自行打包时需要）

## 源码运行

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -U pip
.\.venv\Scripts\pip install -r requirements/runtime.txt

.\.venv\Scripts\python main.py
```

## 构建 Windows exe

```powershell
.\.venv\Scripts\pip install -r requirements/dev.txt
powershell -ExecutionPolicy Bypass -File .\tools\build.ps1
```

产物位于 `dist\AnimeList_v4.exe`，并自动复制到根目录 `AnimeList_v4.exe`。

## 打包发布目录

```powershell
# 生成用于公开发布的清洁完整包（推荐）
.\.venv\Scripts\python tools\package_release.py --out ..\.. --name AnimeList_v4.6-full-win64 --clean

# 本地自用包（保留个人已看、用户名与补番计划）
.\.venv\Scripts\python tools\package_release.py --out ..\..
```

默认在上级目录生成通用的 `AnimeList_v4_release\` 文件夹与 `AnimeList_v4_release.zip`，不再为每个小版本单独建立 4.6 命名的 release 文件夹。`--clean` 会清空补番计划、移除手动排期与 `user_data.json`，并从 `app_state.json` 中移除用户名等个人信息。生成的 zip 包含 exe、`date/` 本地数据、`README.md` 与 `LICENSE`，可直接上传到 GitHub Release。

## 数据说明

- 榜单、人物与角色数据来自 [bangumi/Archive](https://github.com/bangumi/Archive)。
- 新番排期数据来自 Bangumi 日历与 Yuc.wiki。
- 使用完整包时数据已就绪；源码运行时，首次启动或点击“更新数据”会下载归档包并在软件同目录生成 `date/`。
- 仓库本身不包含榜单数据、用户观看记录与补番计划；GitHub Release 完整包已移除个人补番计划、手动排期、观看记录和用户名。
- 本项目与 Bangumi 官方无隶属关系；数据版权归 Bangumi 及贡献者所有。

## 目录

```text
main.py                 Python 主程序与后端接口
index.html              前端界面（v4.6 霓虹磨砂主题与转场动效）
bgm.ico                 项目图标
AnimeList_v4.exe        程序本体（构建产物）
README.md               项目说明
LICENSE                 GPL-3.0 许可证
requirements/
  runtime.txt           运行时依赖
  dev.txt               开发/打包依赖
tools/
  build.ps1             构建 exe
  package_release.py    生成可直接运行的发布目录与 zip
date/                   本地运行时数据
```

## 许可证

本项目使用 **GNU General Public License v3.0** 开源，详见 [LICENSE](LICENSE)。

Copyright (C) 2026 AnimeList contributors

## 第三方依赖与数据来源

| 组件 | 许可证 |
|---|---|
| requests | Apache-2.0 |
| urllib3 | MIT |
| certifi | MPL-2.0 |
| charset-normalizer | MIT |
| idna | BSD-3-Clause |
| beautifulsoup4 | MIT |
| soupsieve | MIT |
| pywebview | BSD-3-Clause |
| pythonnet | MIT |
| clr-loader | MIT |
| bottle | MIT |
| proxy-tools | MIT |
| cffi | MIT |
| pycparser | BSD-3-Clause |
| pyinstaller | GPL-2.0 with bootloader exception |

数据来源：Bangumi Archive、Bangumi 日历、Yuc.wiki。界面排版参考《女神异闻录 3 Reload》的斜体标题、章节编号与色块分区语言，仅作风格致敬，不包含其任何素材。
