/* DSH 教程网站 —— 交互脚本 */
(function () {
  var $ = function (s) { return document.querySelector(s); };
  var $$ = function (s) { return Array.prototype.slice.call(document.querySelectorAll(s)); };

  // ---- 侧边栏开关 ----
  var menuBtn = $('#menu-btn'), overlay = $('#overlay'), sidebar = $('#sidebar');
  if (menuBtn) menuBtn.addEventListener('click', function () {
    sidebar.classList.toggle('open'); overlay.classList.toggle('show');
  });
  if (overlay) overlay.addEventListener('click', function () {
    sidebar.classList.remove('open'); overlay.classList.remove('show');
  });

  // ---- 当前页高亮 ----
  var here = location.pathname.split('/').pop() || 'index.html';
  var navKey = document.body.getAttribute('data-nav') || here;
  $$('#sidebar .toc-ch a').forEach(function (a) {
    if (a.getAttribute('href') === here) a.classList.add('active');
  });
  $$('#topbar nav a').forEach(function (a) {
    var href = a.getAttribute('href');
    if (href === here || (navKey !== here && href.indexOf(navKey) === 0)) a.classList.add('active');
  });

  // ---- 回到顶部 ----
  var topBtn = $('#top-btn');
  if (topBtn) {
    window.addEventListener('scroll', function () {
      topBtn.style.display = window.scrollY > 600 ? 'block' : 'none';
    });
    topBtn.addEventListener('click', function () { window.scrollTo({ top: 0, behavior: 'smooth' }); });
  }

  // ---- 全站搜索 ----
  var search = $('#global-search'), results = $('#search-results'), idx = window.SEARCH_INDEX || [];
  if (search && results) {
    search.addEventListener('input', function () {
      var q = this.value.trim().toLowerCase();
      if (!q) { results.classList.remove('open'); return; }
      var hits = [];
      idx.forEach(function (item) {
        var ti = (item.part + ' ' + item.title + ' ' + (item.keywords || '')).toLowerCase();
        var si = (item.sections || []).map(function (s) { return s.t; }).join(' ').toLowerCase();
        if (ti.indexOf(q) >= 0) hits.push({ kind: '章节', part: item.part, t: item.title, file: item.file, anchor: '' });
        (item.sections || []).forEach(function (s) {
          if (s.t.toLowerCase().indexOf(q) >= 0)
            hits.push({ kind: '小节', part: item.part, t: s.t, file: item.file, anchor: '#' + s.id });
        });
      });
      results.innerHTML = hits.slice(0, 24).map(function (h) {
        return '<a href="' + (window.SITE_ROOT || '') + h.file + h.anchor + '"><span class="sr-kind' + (h.kind === '小节' ? ' sec' : '') + '">' +
          h.kind + '</span>' + h.t + '<div style="font-size:11px;color:var(--ink-soft)">' + h.part + '</div></a>';
      }).join('') || '<div class="empty">没有匹配「' + q + '」的章节</div>';
      results.classList.add('open');
    });
    document.addEventListener('click', function (e) {
      if (!e.target.closest('#search-wrap')) results.classList.remove('open');
    });
  }

  // ---- 通用筛选器（模块库 / 事件表）----
  // 用法：容器 [data-filter-root]；项 [data-filter-item] 带 data-text 与 data-group
  var root = $('[data-filter-root]');
  if (root) {
    var items = $$('[data-filter-item]');
    var input = $('#filter-input'), chips = $$('.chip[data-group]'), count = $('#result-count');
    var activeGroup = '*';
    function apply() {
      var q = (input && input.value || '').trim().toLowerCase();
      var n = 0;
      items.forEach(function (it) {
        var okG = activeGroup === '*' || it.getAttribute('data-group') === activeGroup;
        var okQ = !q || it.getAttribute('data-text').toLowerCase().indexOf(q) >= 0;
        var show = okG && okQ;
        it.style.display = show ? '' : 'none';
        if (show) n++;
      });
      if (count) count.textContent = '共 ' + n + ' 项';
    }
    if (input) input.addEventListener('input', apply);
    chips.forEach(function (c) {
      c.addEventListener('click', function () {
        chips.forEach(function (x) { x.classList.remove('active'); });
        c.classList.add('active'); activeGroup = c.getAttribute('data-group'); apply();
      });
    });
    apply();
  }

  // ---- Mermaid ----
  if (window.mermaid) {
    mermaid.initialize({ startOnLoad: true, theme: 'neutral', securityLevel: 'loose',
      flowchart: { htmlLabels: true, curve: 'basis' }, sequence: { useMaxWidth: true } });
  }

  // ---- 阅读进度条 ----
  var prog = $('#progress');
  if (prog) {
    var tick = function () {
      var h = document.documentElement, max = h.scrollHeight - h.clientHeight;
      prog.firstElementChild.style.width = (max > 0 ? (h.scrollTop / max) * 100 : 0) + '%';
    };
    window.addEventListener('scroll', tick, { passive: true }); tick();
  }

  // ---- 页内目录 scroll-spy ----
  var outline = $('#outline');
  if (outline) {
    var links = $$('#outline a[data-sec]');
    var map = {};
    links.forEach(function (a) { map[a.getAttribute('data-sec')] = a; });
    var spy = new IntersectionObserver(function (es) {
      es.forEach(function (e) {
        if (e.isIntersecting) {
          links.forEach(function (a) { a.classList.remove('active'); });
          var a = map[e.target.id];
          if (a) { a.classList.add('active'); a.scrollIntoView({ block: 'nearest' }); }
        }
      });
    }, { rootMargin: '-80px 0px -70% 0px' });
    links.forEach(function (a) {
      var t = document.getElementById(a.getAttribute('data-sec'));
      if (t) spy.observe(t);
    });
  }

  // ---- 源码文件树（SRC_TREE 渲染，body[data-src] 标记当前文件）----
  var treeBox = $('#src-tree');
  if (treeBox && window.SRC_TREE) {
    var cur = document.body.getAttribute('data-src') || '';
    var host = treeBox.getAttribute('data-host') || '.';
    var gkeys = Object.keys(window.SRC_TREE).sort();
    treeBox.innerHTML = gkeys.map(function (g) {
      var pkgs = window.SRC_TREE[g], pkeys = Object.keys(pkgs).sort();
      var n = pkeys.reduce(function (s, p) { return s + pkgs[p].length; }, 0);
      var open = host === '.' || g === 'core' ? ' open' : '';
      var inner = pkeys.map(function (p) {
        var files = pkgs[p].map(function (f) {
          var cls = f.p === cur ? ' class="cur"' : '';
          var dot = f.a ? '<span class="ann-dot" title="已注解"></span>' : '';
          return '<li' + cls + '><a href="' + host + '/' + f.p + '">' + f.f + '</a>' + dot + '</li>';
        }).join('');
        return '<li class="tp"><details><summary>' + p + '</summary><ul>' + files + '</ul></details></li>';
      }).join('');
      return '<li class="tg"><details' + open + '><summary>' + g +
        '<span class="tn">' + n + '</span></summary><ul>' + inner + '</ul></details></li>';
    }).join('');
    var curA = treeBox.querySelector('li.cur > a');
    if (curA && curA.scrollIntoView) curA.scrollIntoView({ block: 'center' });
  }

  // ---- 源码行号锚点：点击行号高亮并写入 #L<n>（Prism 行号异步生成，延迟到 load 后初始化）----
  function initLineAnchors() {
    $$('pre.line-numbers').forEach(function (pre) {
      if (pre.__laInit) return; pre.__laInit = true;
      var rows = pre.querySelector('.line-numbers-rows');
      if (!rows) return;
      var start = parseInt(pre.getAttribute('data-start') || '1', 10);
      var overlay = document.createElement('div');
      overlay.className = 'line-hl';
      overlay.style.display = 'none';
      pre.appendChild(overlay);
      var lh = parseFloat(getComputedStyle(pre).lineHeight) || 20;
      function select(i, push) {
        rows.querySelectorAll('span').forEach(function (s) { s.classList.remove('sel'); });
        var span = rows.children[i];
        if (!span) return;
        span.classList.add('sel');
        overlay.style.display = 'block';
        overlay.style.top = (span.offsetTop) + 'px';
        overlay.style.height = lh + 'px';
        if (push !== false) history.replaceState(null, '', '#L' + (start + i));
      }
      rows.addEventListener('click', function (e) {
        var i = Array.prototype.indexOf.call(rows.children, e.target);
        if (i >= 0) select(i);
      });
      var m = (location.hash || '').match(/^#L(\d+)$/);
      if (m && select(parseInt(m[1], 10) - start, false)) pre.scrollIntoView();
    });
  }
  if (document.readyState === 'complete') initLineAnchors();
  else window.addEventListener('load', initLineAnchors);

  // ---- 接口表 / 任意 #L 链接：滚动到对应代码块并选中行 ----
  function lineSelect(line) {
    var done = false;
    $$('pre.line-numbers').forEach(function (pre) {
      if (done) return;
      var rows = pre.querySelector('.line-numbers-rows');
      if (!rows) return;
      var start = parseInt(pre.getAttribute('data-start') || '1', 10);
      var i = line - start;
      if (i >= 0 && i < rows.children.length) {
        pre.scrollIntoView({ block: 'start', behavior: 'smooth' });
        setTimeout(function () {
          var span = rows.children[i];
          if (!span) return;
          rows.querySelectorAll('span').forEach(function (s) { s.classList.remove('sel'); });
          span.classList.add('sel');
          var overlay = pre.querySelector('.line-hl');
          if (overlay) {
            var lh = parseFloat(getComputedStyle(pre).lineHeight) || 20;
            overlay.style.display = 'block';
            overlay.style.top = span.offsetTop + 'px';
            overlay.style.height = lh + 'px';
          }
        }, 350);
        done = true;
      }
    });
    return done;
  }
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[href^="#L"]');
    if (!a) return;
    var m = a.getAttribute('href').match(/^#L(\d+)$/);
    if (m && lineSelect(parseInt(m[1], 10))) e.preventDefault();
  });
})();

/* 书库导航：阅读页与章节页都引用本文件，因此不必逐页改 HTML。 */
(function () {
  var bar = document.getElementById('topbar');
  if (bar && !document.getElementById('lib-back')) {
    var back = document.createElement('a');
    back.id = 'lib-back';
    back.className = 'lib-back';
    back.href = '/';
    back.textContent = '书库';
    var menu = document.getElementById('menu-btn');
    if (menu && menu.parentNode === bar) bar.insertBefore(back, menu.nextSibling);
    else bar.insertBefore(back, bar.firstChild);
  }
  var nav = bar && bar.querySelector('nav');
  if (nav && !nav.querySelector('a.lib-guide')) {
    var guide = document.createElement('a');
    guide.className = 'lib-guide';
    guide.href = '/dsh/guide.html';
    var icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    icon.setAttribute('class', 'icon');
    icon.setAttribute('aria-hidden', 'true');
    var use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#i-layers');
    icon.appendChild(use);
    var label = document.createElement('span');
    label.textContent = '导读';
    guide.appendChild(icon);
    guide.appendChild(label);
    var here = location.pathname.split('/').pop() || 'index.html';
    if (here === 'guide.html') guide.classList.add('active');
    var home = nav.querySelector('a[href="index.html"], a[href="/dsh/index.html"], a[href="/dsh/"]');
    if (home && home.nextSibling) nav.insertBefore(guide, home.nextSibling);
    else nav.insertBefore(guide, nav.firstChild);
  }
  if (nav && !nav.querySelector('a.lib-peer')) {
    var peer = document.createElement('a');
    peer.className = 'lib-peer';
    peer.href = '/zh/';
    peer.textContent = '手册';
    nav.appendChild(peer);
  }
  if (nav && !nav.querySelector('a.lib-t3')) {
    var t3 = document.createElement('a');
    t3.className = 'lib-t3';
    t3.href = '/t3/';
    t3.textContent = 'T3 Code';
    var peerLink = nav.querySelector('a.lib-peer');
    if (peerLink) nav.insertBefore(t3, peerLink);
    else nav.appendChild(t3);
  }
  if (nav && !nav.querySelector('a.lib-llm')) {
    var llm = document.createElement('a');
    llm.className = 'lib-llm';
    llm.href = '/learnllm/';
    llm.textContent = 'learn_llm';
    var peerForLlm = nav.querySelector('a.lib-peer');
    if (peerForLlm) nav.insertBefore(llm, peerForLlm);
    else nav.appendChild(llm);
  }
  if (document.body.classList.contains('home') && !document.querySelector('a.lib-icp')) {
    var foot = document.querySelector('footer.site-foot');
    var icp = document.createElement('a');
    icp.className = 'lib-icp';
    icp.href = 'https://beian.miit.gov.cn/';
    icp.target = '_blank';
    icp.rel = 'noopener noreferrer';
    icp.textContent = '粤ICP备2026179804号-1';
    if (foot) foot.appendChild(icp);
    else document.body.appendChild(icp);
  }
  if (document.body.classList.contains('guide')) {
    var links = document.querySelectorAll('#sidebar .toc-ch a[href^="#"]');
    var mark = function () {
      var current = links[0];
      Array.prototype.forEach.call(links, function (a) {
        var el = document.getElementById(a.getAttribute('href').slice(1));
        if (el && el.getBoundingClientRect().top <= 90) current = a;
      });
      Array.prototype.forEach.call(links, function (a) {
        a.classList.toggle('active', a === current);
      });
    };
    if (links.length) {
      window.addEventListener('scroll', mark, { passive: true });
      mark();
    }
  }
})();
