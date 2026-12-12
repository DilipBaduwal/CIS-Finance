(function () {
  const style = document.createElement('style');
  style.textContent = `
.adv-fab{position:fixed;right:20px;bottom:20px;z-index:60;display:flex;align-items:center;gap:9px;border:0;border-radius:999px;padding:12px 18px 12px 12px;background:#6d5dfc;color:#fff;font:700 14px Inter,ui-sans-serif,system-ui,sans-serif;cursor:pointer;box-shadow:0 12px 28px #6d5dfc55}
.adv-fab:hover{background:#5b4be6}
.adv-fab .adv-dot{width:28px;height:28px;border-radius:50%;background:#fff;color:#6d5dfc;display:grid;place-items:center;font-weight:800;font-size:12px}
.adv-pop{position:fixed;right:20px;bottom:78px;z-index:60;width:min(320px,calc(100vw - 40px));background:#fff;color:#101828;border:1px solid #e4e7ec;border-radius:16px;padding:18px;box-shadow:0 18px 44px #10182826;font:14px/1.5 Inter,ui-sans-serif,system-ui,sans-serif}
.adv-pop[hidden]{display:none}
.adv-pop b{display:block;font-size:16px;margin-bottom:4px}
.adv-pop p{margin:0 0 14px;color:#667085}
.adv-pop a{display:inline-block;background:#6d5dfc;color:#fff;text-decoration:none;font-weight:700;border-radius:10px;padding:10px 14px}
.adv-pop a:hover{background:#5b4be6}
.adv-x{position:absolute;right:10px;top:6px;border:0;background:none;font-size:20px;color:#667085;cursor:pointer}
@media(prefers-color-scheme:dark){body.dark .adv-pop{background:#151b24;color:#f2f4f7;border-color:#2c3545}body.dark .adv-pop p,body.dark .adv-x{color:#a3afbf}}`;
  document.head.append(style);

  const pop = document.createElement('div');
  pop.className = 'adv-pop';
  pop.hidden = true;
  pop.setAttribute('role', 'dialog');
  pop.setAttribute('aria-label', 'AI Advisor');
  pop.innerHTML = '<button class="adv-x" type="button" aria-label="Close">×</button>' +
    '<b>Get personalised AI for your needs</b>' +
    '<p>Tell us your company and revenue. We\'ll show what similar healthcare companies are doing with AI and where to start.</p>' +
    '<a href="click-here.html">Open AI Advisor →</a>';
  const fab = document.createElement('button');
  fab.className = 'adv-fab';
  fab.type = 'button';
  fab.setAttribute('aria-expanded', 'false');
  fab.innerHTML = '<span class="adv-dot">AI</span>AI Advisor';
  const toggle = open => {
    pop.hidden = !open;
    fab.setAttribute('aria-expanded', String(open));
  };
  fab.addEventListener('click', () => toggle(pop.hidden));
  pop.querySelector('.adv-x').addEventListener('click', () => toggle(false));
  document.body.append(pop, fab);
  const KEY = 'advisorClosed';
  let closed = false;
  try { closed = sessionStorage.getItem(KEY) === '1'; } catch (error) { /* storage unavailable */ }
  pop.querySelector('.adv-x').addEventListener('click', () => {
    try { sessionStorage.setItem(KEY, '1'); } catch (error) { /* storage unavailable */ }
  });
  if (!closed) toggle(true);
})();
