(function () {
  // 回到顶部
  var topBtn = document.getElementById('top-btn');
  if (topBtn) {
    window.addEventListener('scroll', function () {
      topBtn.classList.toggle('show', window.scrollY > 600);
    }, { passive: true });
    topBtn.addEventListener('click', function () { window.scrollTo({ top: 0, behavior: 'smooth' }); });
  }
  // 点击正文后自动收起移动端侧栏
  var tgl = document.getElementById('menu-tgl');
  if (tgl) {
    document.querySelector('main')?.addEventListener('click', function () {
      if (tgl.checked) tgl.checked = false;
    });
  }
  // 快捷键：← → 翻页
  var prev = document.querySelector('.pagenav .prev');
  var next = document.querySelector('.pagenav .next');
  if (prev || next) {
    document.addEventListener('keydown', function (e) {
      if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return;
      if (e.key === 'ArrowLeft' && prev && !e.metaKey && !e.ctrlKey) prev.click();
      if (e.key === 'ArrowRight' && next && !e.metaKey && !e.ctrlKey) next.click();
    });
  }
  // 索引页搜索
  var q = document.getElementById('q');
  if (!q) return;
  var box = document.getElementById('qr');
  var data = window.__SEARCH__ || null;
  if (!data) { fetch('assets/search.json').then(function (r) { return r.json(); }).then(function (d) { data = d; }); }
  function esc(s) { return s.replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  q.addEventListener('input', function () {
    if (!data) return;
    var kw = q.value.trim().toLowerCase();
    box.innerHTML = '';
    if (kw.length < 1) { box.style.display = 'none'; return; }
    box.style.display = 'block';
    var hits = [];
    data.forEach(function (page) {
      if (page.t.toLowerCase().indexOf(kw) >= 0) hits.push({ f: page.f, t: page.t, sec: '页面标题', id: '' });
      page.h.forEach(function (h) {
        if (h.n.toLowerCase().indexOf(kw) >= 0 && hits.length < 80) {
          hits.push({ f: page.f, t: page.t, sec: h.n, id: h.id });
        }
      });
    });
    if (!hits.length) { box.innerHTML = '<div class="empty">无匹配结果</div>'; return; }
    var frag = document.createDocumentFragment();
    hits.slice(0, 60).forEach(function (h) {
      var d = document.createElement('a');
      d.className = 'r'; d.href = h.f + (h.id ? '#' + h.id : '');
      d.innerHTML = '<b>' + esc(h.t) + '</b><span class="sec">› ' + esc(h.sec) + '</span>';
      frag.appendChild(d);
    });
    box.appendChild(frag);
  });
})();
// 记住语言偏好（供根入口页下次直达）
(function () {
  try {
    var m = location.pathname.match(/\/(zh|en)\//);
    if (m) localStorage.setItem('hb-lang', m[1]);
  } catch (e) {}
})();
