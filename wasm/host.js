import { parse, dashboard } from './bridge.js';
import { editorController } from './editor.js';

const root = document.querySelector('#root');
const icons = new Map();
const short = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' });
const date = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric' });
const full = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
let app, openDraft, editor;
const catalog = {
  list: [], error: '',
  add(entry) {
    if (!icons.has(entry.id)) this.list.push(entry);
    icons.set(entry.id, entry.url);
  },
};

async function request(path, options) {
  // Draft probes run under the server's configured check timeouts.
  const signal = path === 'draft/test' ? undefined : AbortSignal.timeout(10000);
  const response = await fetch(`/api/${path}`, {
    mode: 'same-origin', cache: 'no-store', signal, ...options,
  });
  const text = await response.text();
  if (!response.ok) {
    let message;
    try { message = JSON.parse(text).error; } catch { /* The proxy can return an HTML error page. */ }
    throw Object.assign(new Error(message || `Vesper returned HTTP ${response.status}`), { status: response.status });
  }
  // Config maps may have user-defined keys like "hour" or "at".
  return path === 'snapshot' || path.endsWith('/stats') ? parse(text) : JSON.parse(text);
}

async function mutate(path, payload, method = 'POST') {
  const form = payload instanceof FormData;
  const body = form ? payload : JSON.stringify(payload);
  for (let attempt = 0; ; attempt++) {
    const { token } = await request('csrf');
    const headers = { 'X-Vesper-CSRF': token };
    if (!form) headers['Content-Type'] = 'application/json';
    try { return await request(path, { method, headers, body }); }
    catch (error) { if (attempt || error.status !== 403) throw error; }
  }
}

function localize(tree, now) {
  for (const el of tree.querySelectorAll('[data-date],[data-short],[data-time],time[data-at],[data-day]')) {
    const d = el.dataset;
    const at = Number(d.date ?? d.short ?? d.time ?? d.at ?? d.day);
    if (d.day) el.title = `${date.format(at)} · ${el.title}`;
    if (d.date) el.textContent = date.format(at);
    if (d.short) el.textContent = short.format(at);
    if (d.time) el.textContent = (d.full === undefined && new Date(at).toDateString() === now.toDateString() ? short : full).format(at);
    if (el.localName === 'time') {
      el.dateTime = new Date(at).toISOString();
      el.title = full.format(at);
    }
  }
  for (const fallback of tree.querySelectorAll('[data-icon]')) {
    const url = icons.get(fallback.dataset.icon);
    if (!url?.startsWith('/') || new URL(url, location.href).origin !== location.origin) continue;
    const img = new Image(fallback.width.baseVal.value, fallback.height.baseVal.value);
    img.alt = '';
    img.className = 'service-icon';
    img.onerror = () => img.replaceWith(fallback);
    img.src = url;
    fallback.replaceWith(img);
  }
}

// Keep native focus, expanded details and form values on polling updates.
function patch(parent, next) {
  let node = parent.firstChild;
  for (const fresh of [...next.childNodes]) {
    if (!node) { parent.append(fresh); continue; }
    const sibling = node.nextSibling;
    if (node.nodeName !== fresh.nodeName || node.dataset?.key !== fresh.dataset?.key || node.name !== fresh.name) node.replaceWith(fresh);
    else if (node.nodeType === Node.TEXT_NODE) {
      if (node.data !== fresh.data) node.data = fresh.data;
    } else if (!node.isEqualNode(fresh)) {
      for (const attr of [...node.attributes]) {
        if (attr.name !== 'open' && !fresh.hasAttribute(attr.name)) node.removeAttribute(attr.name);
      }
      for (const attr of fresh.attributes) {
        if (attr.name !== 'open' && node.getAttribute(attr.name) !== attr.value) node.setAttribute(attr.name, attr.value);
      }
      patch(node, fresh);
      if (node instanceof HTMLInputElement && node !== document.activeElement && node.type !== 'file') {
        node.checked = node.defaultChecked;
        if (node.inputMode !== 'numeric') node.value = node.defaultValue;
      }
    }
    node = sibling;
  }
  while (node) { const old = node; node = node.nextSibling; old.remove(); }
}

let width = 640;
const measure = new ResizeObserver(([entry]) => {
  const next = Math.round(entry.contentRect.width);
  if (next > 62 && next !== width) {
    width = next;
    send('draw');
  }
});

function send(action, fields = {}, reset = false) {
  const now = new Date();
  const days = Array.from({ length: 30 }, (_, i) => +new Date(now.getFullYear(), now.getMonth(), now.getDate() + i - 29));
  const frame = app.dispatch({ action, now: +now, days, width, editor: editor?.view(), ...fields });
  if (frame.prompt && confirm(frame.prompt)) return send(action, { ...fields, confirmed: true });
  if (frame.restore) history.replaceState(null, '', `#${frame.restore}`);
  if (frame.hash) location.hash = frame.hash;
  if (frame.navigate) {
    editor?.close();
    editor = undefined;
    if (frame.edit) {
      const controller = editorController({ path: frame.edit, request, mutate, catalog, openDraft,
        draw: reset => { if (editor === controller) send('draw', {}, reset); },
        saved: (path, message) => send('saved', { path, message }),
      });
      editor = controller;
      controller.load();
    }
  }
  for (const effect of frame.requests) execute(effect);
  if (frame.submit) editor?.save(fields.paused ?? false);
  if (!frame.html) return;
  const navigated = frame.navigate || reset;
  const template = document.createElement('template');
  template.innerHTML = frame.html;
  localize(template.content, now);
  if (navigated) root.replaceChildren(template.content);
  else patch(root, template.content);
  const form = root.querySelector('.editor form');
  if (form) form.inert = editor.saving();
  measure.disconnect();
  const chart = root.querySelector('.chart');
  if (chart) measure.observe(chart);
  const title = root.querySelector('h1');
  document.title = title ? `${title.textContent} · Vesper` : 'Vesper';
  if (navigated) {
    scrollTo(0, 0);
    title?.focus({ preventScroll: true });
  }
}

let initialSnapshot;

async function execute(effect) {
  let data;
  try {
    if (!effect.post && effect.path === 'snapshot' && initialSnapshot) {
      const pending = initialSnapshot;
      initialSnapshot = null;
      data = await pending;
    } else {
      data = effect.post ? await mutate(effect.path, effect.body ? JSON.parse(effect.body) : undefined) : await request(effect.path);
    }
  } catch (error) {
    return send('response', { request: effect, error: error.message });
  }
  send('response', { request: effect, data });
}

root.addEventListener('click', event => {
  if (event.target.closest('.skip')) {
    event.preventDefault();
    document.querySelector('#main').focus();
    return;
  }
  const button = event.target.closest('button');
  if (!button) return;
  const d = button.dataset;
  if (d.edit === 'pause') return send('submit', { paused: true });
  if (d.edit) return editor?.click(d);
  if (d.range || d.action) send(d.action ?? 'range', { ...d, seconds: Number(root.querySelector('#duration')?.value ?? 3600) });
});

root.addEventListener('pointermove', event => {
  const svg = event.target.closest('.chart svg');
  if (!svg) return;
  const { x } = new DOMPoint(event.clientX, event.clientY).matrixTransform(svg.getScreenCTM().inverse());
  const points = [...svg.querySelectorAll('[data-x]')];
  if (!points.length) return;
  const d = points.reduce((a, b) => Math.abs(a.dataset.x - x) < Math.abs(b.dataset.x - x) ? a : b).dataset;
  const cursor = svg.querySelector('.chart-cursor');
  cursor.setAttribute('x1', d.x);
  cursor.setAttribute('x2', d.x);
  cursor.style.display = '';
  const label = svg.previousElementSibling;
  label.innerHTML = '<b></b>';
  label.firstChild.textContent = full.format(+d.at);
  label.append(d.info);
  if (+d.failed) {
    const failed = document.createElement('span');
    failed.className = 'bad';
    failed.textContent = ` · ${d.failed} failed`;
    label.append(failed);
  }
});

root.addEventListener('pointerover', event => {
  const bar = event.target.closest('[data-i]');
  if (!bar) return;
  const wrap = bar.closest('.history-wrap');
  const tip = document.createElement('div');
  tip.setAttribute('aria-hidden', 'true');
  tip.style.setProperty('--x', `${bar.getBoundingClientRect().left - wrap.getBoundingClientRect().left + bar.offsetWidth / 2}px`);
  tip.innerHTML = '<div class="beat-pop"><strong></strong><time></time><span class="latency"></span><p></p></div><span class="beat-arrow"></span>';
  const ok = bar.classList.contains('ok');
  tip.querySelector('strong').className = ok ? 'good' : 'bad';
  tip.querySelector('strong').textContent = ok ? 'Passed' : 'Failed';
  tip.querySelector('time').textContent = full.format(+bar.dataset.at);
  tip.querySelector('.latency').textContent = `${bar.dataset.ms} ms`;
  tip.querySelector('p').textContent = bar.dataset.message;
  bar.classList.add('active');
  wrap.append(tip);
});

root.addEventListener('pointerout', event => {
  const svg = event.target.closest('.chart svg');
  if (svg && !svg.contains(event.relatedTarget)) {
    svg.querySelector('.chart-cursor').style.display = 'none';
    svg.previousElementSibling.textContent = '\u00a0';
  }
  const bar = event.target.closest('[data-i]');
  if (bar) {
    bar.classList.remove('active');
    bar.parentElement.nextElementSibling?.remove();
  }
});

root.addEventListener('toggle', ({ target }) => {
  if (target.id === 'channel-kinds' && target.open) send('kinds');
}, true);
root.addEventListener('change', ({ target }) => {
  if (target.id === 'upload') {
    editor?.uploadIcon(target.files[0]);
    target.value = '';
  } else if (target.matches('.editor select')) editor.input(target);
  else if (target.id === 'kind-select') send('select-kind', { value: target.value });
});
root.addEventListener('input', ({ target }) => {
  if (target.matches('.editor input, .editor textarea')) editor.input(target);
});
root.addEventListener('submit', event => {
  event.preventDefault();
  send('submit');
});
window.addEventListener('beforeunload', event => {
  if (editor?.dirty() || editor?.saving()) {
    event.preventDefault();
    event.returnValue = true;
  }
});

try {
  // Fetch the Wasm module, initial snapshot, and icon catalog in parallel
  // instead of waiting for Wasm download and instantiation first.
  const wasmPromise = WebAssembly.instantiateStreaming(fetch('/assets/wasm/dashboard.wasm'));
  initialSnapshot = request('snapshot');
  initialSnapshot.catch(() => {});
  const iconsPromise = request('icons');
  iconsPromise.catch(() => {});
  const { instance } = await wasmPromise;
  const api = dashboard(instance);
  app = api.openDashboard();
  openDraft = api.openDraft;
  iconsPromise.then(data => {
    for (const entry of data.icons.sort((a, b) => a.name.localeCompare(b.name))) catalog.add(entry);
  }, () => { catalog.error = 'Icon catalog unavailable'; }).then(() => {
    editor?.catalogChanged();
    send('draw');
  });
  // Preserve existing bookmarks and incident links when entering the hash router.
  if (/^\/(machines|services|incidents|settings)(\/|$)/.test(location.pathname)) {
    history.replaceState(null, '', `/#${location.pathname}${location.search}`);
  }
  const navigate = () => send('navigate', { path: location.hash.slice(1) });
  window.addEventListener('hashchange', navigate);
  navigate();
  setInterval(() => { if (!document.hidden) send('tick'); }, 5000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) send('visible'); });
} catch (error) {
  root.textContent = 'Could not start Vesper. Check that WebAssembly is enabled and reload.';
  console.error(error);
}
