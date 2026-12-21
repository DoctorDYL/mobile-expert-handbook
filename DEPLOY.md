# 部署说明 · wowagents.cn 书库

站点是纯静态文件，由现有 nginx 直接提供。文档根即本仓库检出目录。

## 路径

| URL | 内容 | 来源 |
|---|---|---|
| `/` | 书库首页（四本书的入口） | 本仓库 `index.html` |
| `/zh/` | 《移动端研发专家养成手册》中文全文 | 本仓库 `zh/`。原站根首页的正文在 `/zh/index.html`，`/zh/…` 与 `/en/…` 章节地址不变 |
| `/en/` | 手册英文占位（同路径，未翻译） | 本仓库 `en/` |
| `/lang.html` | 手册语言选择 | 本仓库 |
| `/dsh/` | 《DSH 源码解析》书根（首页、章节、图解、模块库） | 本仓库提供带书库顶栏的壳；完整构建从 DSH 站点拷入 |
| `/dsh/reader/` | 源码阅读页（约 3562 个 HTML，约 1.3GB） | **不要提交到 GitHub。** 只放在这台 nginx 上 |
| `/t3/` | 《T3 Code 源码架构精解》全文（9 章、侧栏、搜索） | 本仓库 `t3/`。Docsify、Mermaid、Prism 已放在 `t3/vendor/`，页面不请求外网 CDN |
| `/learnllm/` | learn_llm（交互式大模型教程） | **不在本仓库。** 单独构建的 Next.js 静态导出（`output: "export"`，`NEXT_PUBLIC_BASE_PATH=/learnllm`），已放在服务器 `/www/wwwroot/wowagents.cn/learnllm/` |

ICP 页脚（`粤ICP备2026179804号-1` → `https://beian.miit.gov.cn/`）在书库首页、手册首页 `/zh/`、DSH 书首页，以及 `/t3/` 的每一章。

## 建议顺序

不要对本目录做带 `--delete` 的 rsync。`/dsh/reader/`、DSH 章节和 `/learnllm/` 都不由这次同步生成，`--delete` 会把它们删掉。

1. 将本仓库同步到 nginx 文档根。不要加 `--delete`。排除前言样章，避免盖掉服务器上已经构建好的 `dsh/ch-00.html`；排除 `learnllm/`，避免误伤已经放在文档根里的 Next.js 导出：

   ```bash
   rsync -a --exclude '.git' --exclude 'dsh/ch-00.html' --exclude 'learnllm/' ./ /path/to/nginx/root/
   ```

   这一步会带上整本 `/t3/`（`index.html`、各章 Markdown、`overview.md`、`_sidebar.md`、`assets/` 里的两张图、`assets/book.css`、`vendor/` 里的 Docsify / Mermaid / Prism）。不要再从 jsDelivr 拉这些脚本。

   全书导览的文件名是 `t3/overview.md`，不是 `README.md`。这台 nginx 对 `README.md` / `readme.md` 直接 404（文件在磁盘上也不返回），所以 Docsify 首页和侧栏「全书导览与术语表」都请求 `/t3/overview.md`。`t3/README.md` 只留着同一份原文，站点不请求它。若书已经在线上，至少盖回这三个文件：

   ```bash
   cp assets-from-this-repo/t3/overview.md   /path/to/nginx/root/t3/overview.md
   cp assets-from-this-repo/t3/index.html    /path/to/nginx/root/t3/index.html
   cp assets-from-this-repo/t3/_sidebar.md   /path/to/nginx/root/t3/_sidebar.md
   ```

2. 把 DSH 完整构建拷到 `/dsh/`，使阅读器落在 `/dsh/reader/`。这一步会带来章节页、`diagrams.html`、`modules.html` 以及 `assets/search-index.js` 等。

3. 拷贝完成后，用本仓库里的文件盖回去。不要用带 `--delete` 的 rsync。导读页不在 DSH 构建产物里，完整站点拷入不会生成它；第 1 步的仓库同步会带上它，只要不用 `--delete` 就会留下来。仍建议在第 2 步之后显式盖回下面这些文件，避免书首页被构建产物盖掉、或漏掉导读样式：

   ```bash
   cp assets-from-this-repo/dsh/assets/style.css   /path/to/nginx/root/dsh/assets/style.css
   cp assets-from-this-repo/dsh/assets/app.js      /path/to/nginx/root/dsh/assets/app.js
   cp assets-from-this-repo/dsh/assets/guide.css   /path/to/nginx/root/dsh/assets/guide.css
   cp assets-from-this-repo/dsh/guide.html         /path/to/nginx/root/dsh/guide.html
   cp assets-from-this-repo/dsh/index.html         /path/to/nginx/root/dsh/index.html
   ```

   `index.html` 的主按钮指向 `guide.html`，并引用 `assets/guide.css`。`guide.html` 是给第一次阅读的整架说明和从核心向外的路径，章节、图解、模块库仍以 DSH 构建为准。不盖 `index.html` 时，`app.js` 仍会在 `body.home` 上补 ICP，并在顶栏加上「书库」「导读」「T3 Code」「learn_llm」和「手册」，但首页主按钮不会变成「从整体看起」。

   章节页 HTML 里的 `app.js` 查询串由 DSH 构建写死。覆盖 `app.js` 文件后，已缓存旧脚本的浏览器需要刷新一次，顶栏才会出现「导读」。

本仓库自带的 `dsh/ch-00.html` 只是前言样章，方便在阅读器就位前核对版式。完整站点拷入后，保留构建产物里的 `ch-00.html`，不要用仓库里的样章覆盖更新过的正文。

## 书库导航如何出现在 DSH 上

DSH 页面已经引用 `/dsh/assets/app.js` 和 `style.css`。仓库里的 `app.js` 在原脚本之后插入顶栏链接：

- 「书库」→ `/`
- 「导读」→ `/dsh/guide.html`
- 「T3 Code」→ `/t3/`
- 「learn_llm」→ `/learnllm/`
- 「手册」→ `/zh/`

因此阅读器、章节和工具页在盖回 `style.css` 与 `app.js` 后即可回到书库、打开导读，并切换到手册、T3 Code 和 learn_llm，无需改那些 HTML。导读页本身还需要 `guide.html` 和 `assets/guide.css`。

## 不要覆盖的文件

- `/dsh/reader/`：源码阅读树，只存在于 nginx 上。同步仓库时不要用 `rsync --delete`。
- `dsh/ch-00.html`：仓库里是前言样章。上面的 rsync 已排除它。完整 DSH 站点拷入后，保留构建产物里的这一章，不要用样章覆盖。
- `t3/overview.md`：全书导览。nginx 对 `README.md` 返回 404，站点请求的是这个文件。不要用 `t3/README.md` 盖掉它，也不要在同步时删掉它。
- `/learnllm/`：learn_llm 的 Next.js 静态导出，不在本仓库。不要把仓库同步进这个目录，不要用 `rsync --delete` 把它删掉。
- `dsh/assets/search-index.js` 以及构建产物里的其他章节页：不要用仓库里没有的内容去填，也不要在同步时删掉。
