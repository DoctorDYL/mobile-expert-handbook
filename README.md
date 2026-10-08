# 📱 移动端专家手册 · Mobile Expert Handbook

> 面向入职应届生的 **3 个月移动端养成体系**：iOS/Android 双平台对照学习（不割裂、从日常用法下探到系统层），覆盖 RN / KMP / Tauri 跨平台框架与选型方法论，配套考核题库与实战项目链。学完目标：移动端研发专家（高级预备，L4）。

**规模**：41 个文档 · 约 3.5 万行 · 118 幅 ASCII 图示 · 431 道高频问答 · 13 轮内容迭代（v1.3）

| | English |
|---|---|
| A 3-month, mentor-ready curriculum that turns new graduates into senior-track mobile engineers. iOS and Android are taught **side by side** (from daily APIs down to the system level: rendering pipeline, GC/ARC, Binder/Mach IPC, AOSP/XNU, ART/LLVM), plus cross-platform deep dives into React Native, KMP and Tauri with a selection framework. **This site is multilingual-ready: Chinese is complete (`/zh/`); English structure is reserved (`/en/`) and not yet translated.** |

---

## 🚀 快速开始

**在线浏览（GitHub Pages）**：推送本仓库后启用 Pages 即可（见下节）。

**本地浏览**：无需任何依赖，二选一——

```bash
# 方式一：直接双击打开
open index.html          # macOS

# 方式二：起一个本地服务（推荐，体验与 Pages 一致）
cd mobile-expert-handbook-html
python3 -m http.server 8000
# 浏览器访问 http://127.0.0.1:8000
```

## 🌐 多语言架构（i18n）

```
index.html          默认入口 = 中文首页（链接已指向 /zh/，直达内容）
lang.html           语言选择页（备用；多语言启用后可改回默认入口）
├── zh/             中文 · 完整站点（41 页 + 全量单页版 + 客户端搜索）
└── en/             English · 占位预留（41 个同路径骨架页，未翻译）
```

> 根路径当前**默认进入中文版**（`index.html` 为中文首页）。若未来英文翻译完成后想恢复"语言检测/选择"作为默认入口：把 `lang.html` 的内容复制为 `index.html`，并删除 `build/build_html.py` 中"根入口：默认中文首页"代码段即可（脚本内已注释标记）。

- **每页侧边栏顶部有语言切换按钮**（中文页 → `🌐 English`，占位页 → `🌐 中文`），同路径跳转。
- `/en/` 下每个页面均已预留：英文标题、对应中文版的返回链接、以及该章**待翻译小节的结构清单**——未来翻译时逐页替换内容即可，无需改架构。

**如何新增/启用一门语言**（以日语为例）：

1. 在构建源目录建立 `mobile-expert-handbook-ja/`，按**与中文源完全相同的相对路径**放入译文 `.md`；
2. 在 `build/build_html.py` 的 `LANGS` 注册表中加入 `"ja": {"src": <路径>, "translated": True}`，并在 `EN_GROUPS`/标题表中补充分组与页面标题映射；
3. 重跑构建脚本，`/ja/` 即替换占位成为完整站点，根入口与语言切换自动生效。

## 📦 GitHub Pages 部署

本仓库为**纯静态站点**（无构建依赖、无 Jekyll），两种启用方式任选：

**方式 A · 分支部署（最简）**
> Repo → Settings → Pages → Source: `Deploy from a branch` → Branch: `main` / `/ (root)` → Save

**方式 B · Actions 部署（已附工作流）**
> Repo → Settings → Pages → Source: `GitHub Actions`。仓库已含 `.github/workflows/deploy.yml`，push 到 `main` 即自动发布整站。

> 提示：仓库根的 `.nojekyll` 已就位，可避免 Jekyll 处理下划线/中文路径资源。

## 🗂 站点结构

```
mobile-expert-handbook-html/
├── index.html                 # 语言入口（检测/选择/记忆）
├── zh/                        # 中文完整站点
│   ├── index.html             # 手册总览 + 站内搜索（41 页 1109 个小节标题）
│   ├── 00-总览/ … 07-附录/     # 8 组 41 页
│   ├── handbook-full.html     # 全量单页版（全文搜索/打印/PDF）
│   └── assets/search.json     # 搜索索引
├── en/                        # English 占位（同路径 41 页，结构预留）
├── build/                     # 构建工具（可复现整站）
│   ├── build_html.py          # 多语言构建脚本
│   └── html_assets/           # 样式与交互（构建时内联进各页）
├── .github/workflows/deploy.yml
├── .nojekyll
└── README.md
```

## 📚 内容结构（中文完整版）

| 阶段 | 周次 | 主题 | 结束能力 |
|---|---|---|---|
| 一 · 双平台基础 | W1-3 | 工具链 / Kotlin↔Swift / Java↔ObjC 史 / 命令式+声明式 UI / 生命周期 / 构建签名 | 会写 |
| 二 · 核心机制 | W4-6 | 渲染管线 / GC↔ARC / Handler↔RunLoop↔协程 / 启动链路 / Binder↔Mach / 网络存储 | 懂原理 |
| 三 · 核心难点 | W7-8 | 性能六维体系 / 卡顿与启动优化 / Crash·ANR 治理 / 安全攻防 / 动态化热修 | 能优化 |
| 四 · 跨平台框架 | W9-10 | 演进全景 / RN 新架构 / KMP / Tauri 2 / 六维选型决策树 | 跨边界 |
| 五 · 专家视野 | W11-12 | 架构演进与组件化 / Gradle↔Xcode / APM 体系 / AOSP↔XNU / ART↔LLVM / 前沿 | 能架构 |
| 配套 | — | 480 学时路线图 / 能力模型与考核 / 题库（每日一题+阶段卷）/ P1-P3 实战项目 / 结业答辩标准 | — |

每章统一结构：**本章导读 → 用法/原理/演进/系统层（穿插 ASCII 图）→ 补充节（命令 cookbook/报错手册）→ 高频考点问答 → 常见误解澄清 → Lab → Checkpoint**。

## 🔧 从 Markdown 源重建

本仓库的 `zh/` 与 `en/` 为构建产物；正文源文件位于仓库外的 `mobile-expert-handbook/`（Markdown）。更新流程：

```bash
# 1. 修改 Markdown 源
# 2. 重跑构建（生成 zh/ en/ 与根入口；不会触碰 README/.git/.github 等）
python3 build/build_html.py
# 3. 提交
git add -A && git commit -m "docs: update content"
```

站点特性：侧边栏目录树、页间上一页/下一页（支持 ← → 键）、客户端搜索、ASCII 图示等宽渲染、自动深色模式、打印友好、移动端自适应。

## 📈 维护与迭代

- 当前版本 **v1.3**：9 批初稿创作 + 13 轮真实迭代（准确性/广度/深度/演进史/考核闭环/坡度/自足性/图示问答/全书勘误与标题图标），全过程见站内《00-总览/04-迭代日志》。
- 带教运营机制：每期结束后按学员卡点数据滚动修订；平台/框架大版本发布后 1 个月内更新对应"当前主流"小节。
- 翻译路线：`/en/` 结构已预留，欢迎按章节提 PR（保持与中文源相同的文件路径与 Markdown 结构）。
