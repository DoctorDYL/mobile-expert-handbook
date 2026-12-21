#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多语言版构建脚本：将 Markdown 手册构建为语言分区的静态站点。

当前线上文档根就是本仓库，不再由本脚本覆盖：
  index.html            书库首页（四本书入口，手工维护）
  lang.html             手册语言选择（手工维护）
  assets/               书库与手册共用样式
  zh/ en/               手册
  dsh/                  《DSH 源码解析》壳；reader/ 不入库
本脚本仍把产物写到 mobile-expert-handbook-html/，且源 Markdown 不在本仓库。
不要用它覆盖仓库根。阅读样式以 /assets/library.css 与 /assets/handbook.css 为准。

目录结构（历史 OUT）：
  index.html            语言入口（自动检测 + 手动选择，localStorage 记忆）
  zh/                   中文完整站点（41 页 + 单页版 + 搜索）
  en/                   英文占位站点（同结构预留，未翻译，仅骨架页）
  README.md             仓库说明（构建时不触碰）
  .nojekyll / .github/  GitHub Pages 配置（构建时不触碰）

新增语言步骤：①在 Prepare 下建 mobile-expert-handbook-<lang>/ 放译文（同名路径）
②在下方 LANGS 注册 translated: True ③重跑本脚本。
"""
import os, re, json, html, shutil
import markdown
from markdown.extensions.toc import TocExtension

SRC_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_ZH = os.path.join(SRC_ROOT, "mobile-expert-handbook")
OUT = os.path.join(SRC_ROOT, "mobile-expert-handbook-html")

# ---------------- 语言注册表 ----------------
LANGS = {
    "zh": {"src": SRC_ZH, "translated": True},
    "en": {"src": None, "translated": False},   # 结构预留，暂未翻译
}

EN_GROUPS = {
    "00-总览": "Overview",
    "01-阶段一-双平台基础": "Stage 1 · Foundations",
    "02-阶段二-核心机制": "Stage 2 · Core Mechanisms",
    "03-阶段三-核心难点": "Stage 3 · Hard Problems",
    "04-阶段四-跨平台框架": "Stage 4 · Cross-Platform",
    "05-阶段五-专家知识": "Stage 5 · Expert Topics",
    "06-考核与实战": "Assessment & Projects",
    "07-附录": "Appendix",
}
EN_TITLES = {
    "README.md": "Handbook Overview",
    "00-总览/01-手册使用指南.md": "01 · How to Use This Handbook",
    "00-总览/02-三个月学习路线图.md": "02 · 3-Month Learning Roadmap",
    "00-总览/03-能力模型与考核体系.md": "03 · Competency Model & Assessment",
    "00-总览/04-迭代日志.md": "04 · Iteration Log",
    "01-阶段一-双平台基础/01-开发环境与工具链.md": "01 · Dev Environment & Toolchain",
    "01-阶段一-双平台基础/02-语言双轨-Kotlin与Swift.md": "02 · Kotlin & Swift in Parallel",
    "01-阶段一-双平台基础/03-历史语言-Java与Objective-C.md": "03 · Legacy: Java & Objective-C",
    "01-阶段一-双平台基础/04-命令式UI-View体系与UIKit.md": "04 · Imperative UI: Views & UIKit",
    "01-阶段一-双平台基础/05-声明式UI-Compose与SwiftUI.md": "05 · Declarative UI: Compose & SwiftUI",
    "01-阶段一-双平台基础/06-组件-生命周期与应用架构.md": "06 · Components & Lifecycles",
    "01-阶段一-双平台基础/07-构建-签名-发布流程.md": "07 · Build, Signing & Release",
    "02-阶段二-核心机制/01-渲染管线与绘制原理.md": "01 · Rendering Pipeline",
    "02-阶段二-核心机制/02-内存管理-GC与ARC.md": "02 · Memory: GC & ARC",
    "02-阶段二-核心机制/03-并发模型-Handler-RunLoop与协程.md": "03 · Concurrency: Handler / RunLoop / Coroutines",
    "02-阶段二-核心机制/04-进程模型与启动流程.md": "04 · Process Model & Startup",
    "02-阶段二-核心机制/05-IPC-Binder与Darwin消息.md": "05 · IPC: Binder & Darwin Messages",
    "02-阶段二-核心机制/06-网络-存储-系统能力.md": "06 · Networking, Storage & System APIs",
    "03-阶段三-核心难点/01-性能优化体系总纲.md": "01 · Performance Framework",
    "03-阶段三-核心难点/02-流畅性与卡顿治理.md": "02 · Smoothness & Jank Control",
    "03-阶段三-核心难点/03-稳定性-Crash-ANR与治理.md": "03 · Stability: Crashes & ANR",
    "03-阶段三-核心难点/04-安全-签名与隐私.md": "04 · Security & Privacy",
    "03-阶段三-核心难点/05-动态化与热修复.md": "05 · Dynamic Delivery & Hotfix",
    "04-阶段四-跨平台框架/01-跨平台技术演进全景.md": "01 · Cross-Platform Landscape",
    "04-阶段四-跨平台框架/02-React-Native-架构与原理.md": "02 · React Native",
    "04-阶段四-跨平台框架/03-KMP-架构与原理.md": "03 · KMP",
    "04-阶段四-跨平台框架/04-Tauri-架构与原理.md": "04 · Tauri",
    "04-阶段四-跨平台框架/05-框架横向对比与选型.md": "05 · Comparison & Selection",
    "05-阶段五-专家知识/01-架构演进与大型工程.md": "01 · Architecture & Large Codebases",
    "05-阶段五-专家知识/02-构建系统深度-Gradle与Xcode.md": "02 · Build Systems: Gradle & Xcode",
    "05-阶段五-专家知识/03-APM与质量保障体系.md": "03 · APM & Quality",
    "05-阶段五-专家知识/04-系统层原理-AOSP与Darwin.md": "04 · System Layer: AOSP & Darwin",
    "05-阶段五-专家知识/05-运行时与编译-ART与LLVM.md": "05 · Runtimes & Compilers",
    "05-阶段五-专家知识/06-前沿技术与生态趋势.md": "06 · Frontiers & Trends",
    "06-考核与实战/01-各阶段考核题库.md": "01 · Question Bank",
    "06-考核与实战/02-实战项目清单.md": "02 · Hands-on Projects",
    "06-考核与实战/03-结业答辩与晋级标准.md": "03 · Final Defense & Promotion",
    "07-附录/01-双平台对照速查表.md": "01 · Cheat Sheet",
    "07-附录/02-移动技术演进年表.md": "02 · Timeline 2007–2026",
    "07-附录/03-历史代码库阅读指南.md": "03 · Reading Legacy Codebases",
    "07-附录/04-术语表.md": "04 · Glossary",
}

STRINGS = {
    "zh": {"prev": "← 上一页：", "next": "下一页：", "top": "回到顶部", "full": "📄 全量单页版",
           "brand": "📱 移动端专家手册", "switch": "🌐 English"},
    "en": {"prev": "← Previous: ", "next": "Next: ", "top": "Back to top", "full": "📄 Full single-page",
           "brand": "📱 Mobile Expert Handbook", "switch": "🌐 中文"},
}

# ---------------- 通用工具 ----------------
def cjk_slug(value, sep):
    s = re.sub(r"[^\w\u4e00-\u9fff\- ]", "", value.strip().lower())
    return re.sub(r"[ ]+", sep, s) or "h"

def md2html(text):
    md = markdown.Markdown(extensions=["tables", "fenced_code", "sane_lists",
                                       TocExtension(slugify=cjk_slug)], output_format="html5")
    body = md.convert(text)
    body = re.sub(r'href="([^"]+?)\.md"', r'href="\1.html"', body)
    body = body.replace('README.html"', 'index.html"')
    body = body.replace("<table>", '<div class="tw"><table>').replace("</table>", "</table></div>")
    return body, md.toc_tokens

def collect(src):
    files = []
    if os.path.exists(os.path.join(src, "README.md")):
        files.append("README.md")
    for d in sorted(x for x in os.listdir(src) if os.path.isdir(os.path.join(src, x))):
        for f in sorted(x for x in os.listdir(os.path.join(src, d)) if x.endswith(".md")):
            files.append(os.path.join(d, f))
    return files

def zh_title(rel):
    with open(os.path.join(SRC_ZH, rel), encoding="utf-8") as f:
        for line in f:
            if line.startswith("# "):
                return line[2:].strip()
    return rel[:-3]

FILES = collect(SRC_ZH)
ZH_TITLES = {rel: zh_title(rel) for rel in FILES}
EN_TITLES_FULL = {rel: EN_TITLES.get(rel, zh_title(rel)) for rel in FILES}

def titles_for(lang):
    return ZH_TITLES if lang == "zh" else EN_TITLES_FULL

def counterpart(lang, out_rel):
    """同路径的另一语言页面（按页面深度回退到仓库根再进入对端语言）。"""
    other = "en" if lang == "zh" else "zh"
    depth = out_rel.count("/")          # zh/index.html=1；zh/<组>/<页>.html=2
    p = out_rel[len(lang) + 1:]
    if other == "en" and p == "handbook-full.html":
        return "../" * depth + "en/index.html"
    return "../" * depth + other + "/" + p

# ---------------- 模板 ----------------
JS = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "html_assets", "site.js"), encoding="utf-8").read()
CSS_LINKS = '<link rel="stylesheet" href="/assets/library.css">\n<link rel="stylesheet" href="/assets/handbook.css">'
LIBBAR = '''<header id="libbar">
  <a class="lib-brand" href="/">移动研发知识站</a>
  <span class="lib-sep" aria-hidden="true">/</span>
  <a class="lib-book" href="/{lang}/">移动端研发专家养成手册</a>
  <nav class="lib-nav" aria-label="切换书籍"><a href="/dsh/">DSH 源码解析</a><a href="/t3/">T3 Code</a><a href="/learnllm/">learn_llm</a></nav>
</header>'''
ICP = '<footer class="site-icp"><a href="https://beian.miit.gov.cn/" target="_blank" rel="noopener noreferrer">粤ICP备2026179804号-1</a></footer>'

def rel_of(out_rel):
    """zh/<path>.html → 对应 FILES 条目（.md）"""
    p = out_rel.split("/", 1)[1]
    if p == "index.html":
        return "README.md"
    return p[:-5] + ".md"

def sidebar(lang, current_out_rel):
    t = titles_for(lang)
    groups, cur, cur_name = [], None, None
    for rel in FILES:
        d = os.path.dirname(rel)
        if d != cur_name:
            cur_name = d
            cur = []
            groups.append((d or "根", cur))
        cur.append(rel)
    prefix = "../" if current_out_rel.count("/") >= 2 else ""  # zh/index.html 在语言根，无前缀；zh/<组>/<页> 才有
    s = STRINGS[lang]
    h = [f'<nav id="side"><div class="side-brand"><a href="{prefix}index.html">{s["brand"]}</a>'
         f'<span class="v">v1.3 · 13 iterations</span></div>',
         f'<a class="lang-sw" href="{counterpart(lang, current_out_rel)}">{s["switch"]}</a>']
    for gname, items in groups:
        label = ("开篇" if lang == "zh" else "Overview") if gname == "根" else (gname if lang == "zh" else EN_GROUPS.get(gname, gname))
        active = " cur-g" if current_out_rel.startswith(lang + "/" + gname + "/") else ""
        h.append(f'<details open class="g{active}"><summary>{html.escape(label)}</summary><ul>')
        for rel in items:
            cls = " cur" if rel == rel_of(current_out_rel) else ""
            href = (prefix + rel[:-3] + ".html") if rel != "README.md" else prefix + "index.html"
            h.append(f'<li><a class="{cls}" href="{href}">{html.escape(t[rel][:42])}</a></li>')
        h.append("</ul></details>")
    if lang == "zh":
        full_href = prefix + "handbook-full.html"
    else:
        full_href = "../" * max(current_out_rel.count("/"), 1) + "zh/handbook-full.html"
    h.append(f'<div class="side-foot"><a href="{full_href}">{s["full"]}</a></div></nav>')
    return "\n".join(h)

def render_page(lang, out_rel, title, body):
    s = STRINGS[lang]
    prefix = "../" if out_rel.count("/") >= 2 else ""
    idx = FILES.index(rel_of(out_rel))
    prev = FILES[idx - 1] if idx > 0 else None
    nxt = FILES[idx + 1] if idx < len(FILES) - 1 else None
    t = titles_for(lang)
    def page_href(r):
        return prefix + "index.html" if r == "README.md" else prefix + r[:-3] + ".html"
    nav = [f'<a class="pn prev" href="{page_href(prev)}">{s["prev"]}{html.escape(t[prev][:24])}</a>' if prev else '<span class="pn"></span>',
           f'<a class="pn next" href="{page_href(nxt)}">{s["next"]}{html.escape(t[nxt][:24])} →</a>' if nxt else '<span class="pn"></span>']
    icp = ICP if out_rel.endswith("/index.html") else ""
    return f"""<!DOCTYPE html>
<html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} · Mobile Expert Handbook</title>
{CSS_LINKS}</head>
<body>
{LIBBAR.format(lang=lang)}
<input type="checkbox" id="menu-tgl">
<label for="menu-tgl" id="menu-btn">☰</label>
<div class="layout">
{sidebar(lang, out_rel)}
<main><article class="md">
{body}
</article>
<nav class="pagenav">{''.join(nav)}</nav>
{icp}
</main>
</div>
<button id="top-btn" title="{s["top"]}">▲</button>
<script>{JS}</script>
</body></html>"""

# ---------------- 未翻译语言的占位页 ----------------
def placeholder_body(out_rel, rel):
    depth = out_rel.count("/")            # <lang>/index.html=1；<lang>/<组>/<页>.html=2
    zh_link = "../" * depth + "zh/" + ("" if rel == "README.md" else rel[:-3] + ".html")
    outline = []
    with open(os.path.join(SRC_ZH, rel), encoding="utf-8") as f:
        for line in f:
            if line.startswith("## "):
                outline.append(line[3:].strip())
    ol = "".join(f"<li>{html.escape(o[:70])}</li>" for o in outline[:40])
    return f"""<div class="placeholder">
<h1>🚧 {html.escape(EN_TITLES_FULL[rel])}</h1>
<p class="p-tag">Coming soon · Structure reserved</p>
<p>This section has not been translated yet. The full content is available in
<a href="{zh_link}">the Chinese version</a>. The structure below lists the sections
reserved for translation.</p>
<div class="p-outline"><b>Reserved sections</b><ol>{ol}</ol></div>
<a class="p-back" href="{zh_link}">← 看中文版 / Read the Chinese version</a>
</div>"""

# ---------------- 清理与构建 ----------------
PROTECTED = {".git", ".github", "README.md", ".nojekyll", "build", ".gitignore", "LICENSE"}
if os.path.exists(OUT):
    for x in os.listdir(OUT):
        if x not in PROTECTED:
            p = os.path.join(OUT, x)
            shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
os.makedirs(OUT, exist_ok=True)

# --- 中文站点（完整） ---
zh_dir = os.path.join(OUT, "zh")
search_entries = []
for rel in FILES:
    text = open(os.path.join(SRC_ZH, rel), encoding="utf-8").read()
    body, toks = md2html(text)
    out_rel = "index.html" if rel == "README.md" else rel[:-3] + ".html"
    out_path = os.path.join(zh_dir, out_rel)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(render_page("zh", "zh/" + out_rel, ZH_TITLES[rel], body))
    heads = []
    def walk(ts):
        for tk in ts:
            heads.append({"id": tk["id"], "n": tk["name"]})
            walk(tk.get("children", []))
    walk(toks)
    search_entries.append({"f": out_rel, "t": ZH_TITLES[rel], "h": heads})

readme_body, _ = md2html(open(os.path.join(SRC_ZH, "README.md"), encoding="utf-8").read())
hero = """
<div class="hero"><h1>移动端研发专家养成手册</h1>
<p class="sub">3 个月 · 12 周 · 480 有效学时 · iOS/Android 双平台对照 · RN/KMP/Tauri · v1.2（12 轮迭代）</p>
<div class="stats"><span>41 个文档</span><span>约 3.5 万行</span><span>118 幅图示</span><span>431 道高频问答</span></div>
<div class="search-box"><input id="q" type="search" placeholder="搜索章节标题或小节，如：Binder / 离屏渲染 / 重组 / 灰度 …"><div id="qr"></div></div>
</div>"""
zh_index = render_page("zh", "zh/index.html", ZH_TITLES["README.md"], hero + readme_body)
zh_index = zh_index.replace("<script>", '<script>window.__SEARCH__=' + json.dumps(search_entries, ensure_ascii=False) + ';</script>\n<script>', 1)
open(os.path.join(zh_dir, "index.html"), "w", encoding="utf-8").write(zh_index)
os.makedirs(os.path.join(zh_dir, "assets"), exist_ok=True)
with open(os.path.join(zh_dir, "assets", "search.json"), "w", encoding="utf-8") as f:
    json.dump(search_entries, f, ensure_ascii=False)

# 中文全量单页版
parts = ['<h1>移动端研发专家养成手册（全量单页版）</h1>',
         '<p class="fold-note">便于全文搜索与打印，按阶段顺序合并全部文档。</p>']
def full_links(body, srcdir):
    def fix(m):
        h = m.group(1)
        if h.startswith(("../", "http", "#")):
            h2 = h[3:] if h.startswith("../") else h
        else:
            h2 = (srcdir + "/" + h) if srcdir else h
        return 'href="' + h2 + '"'
    return re.sub(r'href="([^"]+)"', fix, body)
for i, rel in enumerate(FILES, 1):
    body, _ = md2html(open(os.path.join(SRC_ZH, rel), encoding="utf-8").read())
    body = full_links(body, os.path.dirname(rel))
    parts.append(f'<section class="doc-sep" id="doc-{i}"><h1>【{i}/{len(FILES)}】{html.escape(ZH_TITLES[rel])}</h1>{body}</section>')
full_page = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>移动端专家手册 · 全量单页版</title>{CSS_LINKS}</head>
<body>{LIBBAR.format(lang="zh")}<div class="layout"><main style="margin:0 auto"><article class="md">{''.join(parts)}</article></main></div>
<button id="top-btn">▲</button><script>{JS}</script></body></html>"""
open(os.path.join(zh_dir, "handbook-full.html"), "w", encoding="utf-8").write(full_page)

# --- 未翻译语言站点（同结构占位） ---
for lang, cfg in LANGS.items():
    if cfg["translated"]:
        continue
    lang_dir = os.path.join(OUT, lang)
    for rel in FILES:
        out_rel = "index.html" if rel == "README.md" else rel[:-3] + ".html"
        out_path = os.path.join(lang_dir, out_rel)
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(render_page(lang, lang + "/" + out_rel, EN_TITLES_FULL[rel], placeholder_body(lang + "/" + out_rel, rel)))

# 仓库根的 index.html / lang.html 是书库门户，由手工页面维护。
# 本脚本只把手册写到 OUT/zh 与 OUT/en，不再生成站点根首页。

print(f"完成：{OUT}")
for lang, cfg in LANGS.items():
    n = len([f for _, _, fs in os.walk(os.path.join(OUT, lang)) for f in fs])
    print(f"  /{lang}/ → {n} 个文件（{'完整内容' if cfg['translated'] else '占位预留'}）")
