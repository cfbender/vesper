import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import YAML from 'yaml';
import { parse, dashboard } from './bridge.js';
import { editorController } from './dist/assets/wasm/editor.js';

const bytes = await readFile(new URL('./dist/assets/wasm/dashboard.wasm', import.meta.url));
const { instance, module } = await WebAssembly.instantiate(bytes);
assert.deepEqual(WebAssembly.Module.imports(module), []);
const { render, openDraft, openDashboard } = dashboard(instance);
const defaultCheck = (kind = 'http') => ({
  kind, name: '', enabled: true, url: null, host: null, port: null, expected_status: 200,
  body_contains: null, headers: {}, follow_redirects: false, token: null,
  expected_interval_seconds: 300, grace_seconds: 60, interval_seconds: null, timeout_seconds: null,
  failure_threshold: null, recovery_threshold: null, stale_after_seconds: null,
});
const now = Date.UTC(2026, 11, 24, 5, 30);
const check = {
  id: 'lab/cloud/http', name: 'HTTP', kind: 'http', health: 'suspect', last_checked: new Date(now),
  message: `it's <script>alert(1)</script> & "bad"`, latency_ms: 88, failures: 1, successes: 0,
  policy: { interval_seconds: 10, timeout_seconds: 5, stale_after_seconds: 60, failure_threshold: 3, recovery_threshold: 2 },
  history: [true, false, true].map((healthy, i) => ({ at: new Date(now - (2 - i) * 30000), healthy, latency_ms: 88, message: 'sample' })),
  stats: {
    windows: [{ seconds: 86400, passes: 99999, failures: 1 }], events: [],
    hours: [1, 3].map((passes, i) => ({ hour: new Date(Date.UTC(2026, 11, 24, i + 1)), passes, failures: 0, latency_avg_ms: 100 + i * 60 })),
  },
};
const service = { id: 'lab/cloud', name: 'Nuage 🛰', icon: "x' onload='bad", description: '', source: 'lab.yaml',
  health: 'suspect', paused: false, maintenance: false, silenced_until: null, checks: [check] };
const view = parse(JSON.stringify({ route: '/', live: true, now, days: [Date.UTC(2026, 11, 24)], busy: false, flash: '',
  machines: [{ id: 'lab', name: 'Lab', site: '', description: '', health: 'suspect', services: [service] }],
  config_revision: '0123456789abcdef', config_writable: false, notifications: [], generated_at: new Date(now),
  started_at: new Date(now), incidents: [] }));
const detail = { ...view, route: '/services/lab/cloud' };

test('overview escapes attributes, supports Unicode and distinguishes stale health', () => {
  assert.match(render(view), /1 service · 1 check · 1 failing/);
  assert.match(render(view), /Nuage 🛰/);
  assert.doesNotMatch(render(view), / onload='/);
  const stale = render({ ...view, live: false });
  assert.match(stale, /Suspect \(last known\)/);
  assert.doesNotMatch(stale, /1 failing/);
  assert.match(render({ ...detail, live: false }), /data-action='recheck' disabled/);
});

test('response history breaks on failure, truncates uptime and escapes evidence', () => {
  const html = render(detail);
  assert.match(html, /99\.99%/);
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script>|class='chart-line' d='[^']*L/);
  assert.match(html, /class='chart-line' d='M52\.0,[\d.]+M630\.0,/);
  assert.equal(html.match(/chart-dot/g).length, 2);
  assert.match(html, /chart-fail/);
});

test('30-day chart weights hourly latency by passing samples', () => {
  const data = structuredClone(detail);
  data.machines[0].services[0].checks[0].range = 720;
  assert.match(render(data), /avg 145 ms/);
});

test('large output retries through the Wasm slice ABI and subsequent renders still work', () => {
  const text = 'abc'.repeat(30000);
  assert.ok(render({ ...view, config_error: text }).includes(text));
  assert.match(render({ ...view, machines: [] }), /No machines are configured/);
});

async function newEditor(mutate, saved) {
  const editor = editorController({ openDraft, path: '/services/new', catalog: { list: [], error: '' }, draw() {}, mutate, saved,
    request: async () => ({ writable: true, revision: 'first', defaults: check.policy, machines: {}, sources: {} }),
  });
  await editor.load();
  for (const [name, value] of Object.entries({ machineId: 'edge', 'newMachine.name': 'Edge', serviceId: 'metrics',
    'service.name': 'Metrics', 'checks.0.check.url': 'http://localhost:8080/' })) editor.input({ name, value });
  return editor;
}

test('retry after a partial save uses the machine revision without recreating it', async () => {
  const writes = [];
  let destination;
  const editor = await newEditor(async (path, body) => {
    writes.push([path, body.revision, body.service?.paused]);
    if (writes.length === 2) throw new Error('Disk full');
    return { revision: 'second' };
  }, path => { destination = path; });
  await editor.save(true);
  assert.equal(editor.view().draft.saveError, 'Disk full');
  assert.ok(editor.dirty());
  await editor.save(true);
  assert.deepEqual(writes, [['machines/edge', 'first', undefined], ['services/edge/metrics', 'second', true],
    ['services/edge/metrics', 'second', true]]);
  assert.equal(destination, '/services/edge/metrics');
  assert.ok(!editor.dirty());
});

test('discard after a 409 uses the compared revision without overwriting the next edit', async t => {
  globalThis.document = { querySelector: () => null };
  globalThis.confirm = () => true;
  t.after(() => { delete globalThis.document; delete globalThis.confirm; });
  let reads = 0;
  const editor = editorController({ openDraft, path: '/services/lab/cloud/edit', catalog: { list: [] }, draw() {},
    request: async () => {
      const revision = ++reads === 1 ? 'initial' : 'compared';
      const cloud = { name: revision, description: '', notifications: true, paused: false, icon: '', depends_on: [],
        maintenance: [], checks: { web: { ...defaultCheck(), url: 'https://example.org/' } } };
      return { revision, machines: { lab: { name: 'Lab', services: { cloud } } }, defaults: check.policy, writable: true, sources: {} };
    },
    mutate: async () => { throw Object.assign(new Error('Conflict'), { status: 409 }); },
  });
  t.after(editor.close);
  await editor.load();
  editor.input({ name: 'service.name', value: 'Mine' });
  await editor.save(false);
  assert.ok(editor.view().draft.canRetry);
  const discard = editor.click({ edit: 'discard' });
  assert.equal(editor.view().draft.service.name, 'compared');
  assert.equal(editor.dirty(), false);
  editor.input({ name: 'service.name', value: 'Next edit' });
  await discard;
  assert.equal(reads, 2);
  assert.equal(editor.view().draft.service.name, 'Next edit');
  assert.equal(editor.view().draft.revision, 'compared');
  assert.ok(editor.dirty());
});

test('editor escapes draft markup and preserves file references in YAML', async () => {
  const editor = await newEditor();
  editor.input({ name: 'service.name', value: `'><script>bad()</script>` });
  editor.input({ name: 'checks.0.check.token.source', value: 'file' });
  editor.input({ name: 'checks.0.check.token.value', value: '/run/secrets/token' });
  const state = editor.view();
  assert.match(state.draft.yaml, /file: ["']?\/run\/secrets\/token/);
  const html = render({ ...view, route: '/services/new', editor: state });
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script>/);
});

test('YAML and save preserve hidden fields and edited secret references', async t => {
  const raw = { name: 'On', description: 'first\nsecond 🛰', paused: true, icon: 'server', notifications: false,
    depends_on: ['lab/storage'], maintenance: [{ start: '2026-12-24T23:00:00Z', end: '2026-12-25T00:00:00Z', repeat_weekly: true }],
    extra: { keep: ['001', null, '2026-12-24', false] }, checks: {
      web: { ...defaultCheck(), url: 'https://example.org/', headers: { Authorization: { env: 'AUTH' } }, extra: 42 },
      port: { ...defaultCheck('tcp'), host: '::1', port: 65535 },
      push: { ...defaultCheck('push'), grace_seconds: 0, token: { file: '/token' } },
    } };
  const config = { machines: { lab: { name: 'Lab', services: { '001': raw } } }, defaults: check.policy, writable: true,
    revision: 'initial-revision', sources: { 'machines/lab/services/001/checks': 'checks.yaml', 'machines/lab/services/0012': 'other.yaml' } };
  let body;
  const editor = editorController({ openDraft, path: '/services/lab/001/edit', catalog: { list: [] }, draw() {},
    request: async () => config, mutate: async (_, data) => { body = data; return {}; }, saved() {} });
  t.after(editor.close);
  await editor.load();
  assert.deepEqual(editor.view().draft.sources.map(s => s.file), ['checks.yaml']);
  editor.input({ name: 'checks.0.headers.0.ref.source', value: 'file' });
  editor.input({ name: 'checks.0.headers.0.ref.value', value: '/run/key' });
  const expected = structuredClone(raw);
  expected.checks.web.headers.Authorization = { file: '/run/key' };
  const exported = structuredClone(expected);
  for (const check of Object.values(exported.checks)) {
    for (const key of Object.keys(check)) if (check[key] === null) delete check[key];
  }
  assert.deepEqual(YAML.parse(editor.view().draft.yaml), { '001': exported });
  await editor.save(true);
  assert.deepEqual(body, { revision: config.revision, service: expected });
});

test('validation blocks writes and identifies invalid fields across check types', t => {
  const session = openDraft();
  t.after(session.close);
  const send = (edit, fields) => session.dispatch({ edit, icons: [], ...fields });
  send('load', { config: { revision: 'first', writable: true, defaults: check.policy, machines: { lab: [] }, names: {}, sources: {} } });
  const input = (name, value) => send('input', { name, value });
  input('serviceId', 'cloud');
  input('service.name', 'Cloud');
  send('add-header');
  send('add-header');
  input('checks.0.headers.0.name', 'X-Token');
  input('checks.0.headers.1.name', 'x-token');
  input('checks.0.check.expected_status', '600');
  send('add-check', { kind: 'tcp' });
  input('checks.1.check.port', '65536');
  send('add-check', { kind: 'push' });
  input('checks.2.id', 'tcp');
  input('checks.2.check.grace_seconds', '-1');
  send('add-window', { start: '2026-12-24T10:00:00Z', end: '2026-12-24T09:59:59Z' });
  const { draft, save } = send('save');
  assert.equal(save, null);
  const [http, tcp, push] = draft.checks;
  assert.deepEqual(draft.errors, {
    'maint:0': 'End must be after start',
    [`check:${http.key}:url`]: 'Enter a URL',
    [`check:${http.key}:expected_status`]: 'Enter an HTTP status from 100 to 599',
    [`check:${http.key}:header:${http.headers[0].key}`]: 'Enter a secret reference',
    [`check:${http.key}:header:${http.headers[1].key}`]: 'Duplicate header',
    [`check:${tcp.key}:host`]: 'Enter a host or IP address',
    [`check:${tcp.key}:port`]: 'Enter a whole number from 1 to 65535',
    [`check:${push.key}:id`]: 'Check IDs must be unique',
    [`check:${push.key}:grace_seconds`]: 'Enter zero or more seconds',
  });
});

test('a late probe stays attached to the edited row after another row is removed', async t => {
  const pending = Promise.withResolvers();
  const editor = await newEditor(() => pending.promise);
  t.after(editor.close);
  await editor.click({ edit: 'add-check', kind: 'tcp' });
  const key = editor.view().draft.checks[1].key;
  const probe = editor.click({ edit: 'test', index: '1' });
  await editor.click({ edit: 'remove-check', index: '0' });
  editor.input({ name: 'checks.0.check.host', value: 'changed' });
  pending.resolve({ results: { [key]: { healthy: true, message: 'Connected', latency_ms: 12 } } });
  await probe;
  const { checks, testing } = editor.view().draft;
  assert.equal(testing, false);
  assert.equal(checks[0].test.result.message, 'Connected');
  assert.equal(checks[0].test.edited, true);
});

test('large dashboard frames retry without losing effects or mixing sessions', t => {
  const first = openDashboard();
  const second = openDashboard();
  t.after(first.close);
  t.after(second.close);
  const input = { now, days: view.days, action: 'navigate', path: detail.route };
  const [request] = first.dispatch(input).requests;
  const data = { ...view, config_error: 'x'.repeat(90000) };
  const frame = first.dispatch({ ...input, action: 'response', request, data });
  assert.ok(frame.html.includes(data.config_error));
  assert.deepEqual(frame.requests.map(r => r.path), ['checks/lab/cloud/http/stats']);
  assert.equal(second.dispatch(input).requests[0].path, 'snapshot');
  assert.equal(first.dispatch(input).navigate, false);
  first.close();
  assert.throws(() => first.dispatch(input), /closed/);
});

function browser(t) {
  const session = openDashboard();
  t.after(session.close);
  const send = (action, fields) => session.dispatch({ action, now, days: view.days, ...fields });
  const reply = (request, data, error) => send('response', { request, data, error });
  const [first] = send('navigate', { path: '/' }).requests;
  assert.equal(first.path, 'snapshot');
  reply(first, view);
  return { send, reply };
}

test('settings ignores pre-reload data and loads the provider catalog once per visit', t => {
  const { send, reply } = browser(t);
  const [initial] = send('navigate', { path: '/settings' }).requests;
  assert.equal(initial.path, 'config');
  const [reload] = send('reload').requests;
  assert.equal(send('reload').requests.length, 0);
  const current = reply(reload, { message: 'Reloaded' }).requests.find(r => r.path === 'config');
  const config = { writable: false, read_only_reason: 'Locked <file>', defaults: check.policy,
    sources: { a: 'lab.yaml', b: 'lab.yaml' }, network: { max_concurrent: 3, max_response_bytes: 1024, allowed_cidrs: [] } };
  reply(current, config);
  const { html } = reply(initial, { ...config, writable: true });
  assert.match(html, /Locked &lt;file&gt;/);
  assert.equal(html.match(/lab\.yaml/g).length, 1);
  const [catalog] = send('kinds').requests;
  assert.equal(catalog.path, 'notifications/kinds');
  assert.equal(send('kinds').requests.length, 0);
  const kinds = ['smtp', 'telegram'].map(kind => ({ kind, name: kind, docs: '', per_incident: false, fields: [] }));
  assert.match(reply(catalog, { kinds }).html, /value='telegram' selected/);
  assert.match(send('select-kind', { value: 'smtp' }).html, /value='smtp' selected/);
  assert.equal(send('kinds').requests.length, 0);
});

test('a pending reload stays locked when the initial config request fails', t => {
  const { send, reply } = browser(t);
  const [config] = send('navigate', { path: '/settings' }).requests;
  const [reload] = send('reload').requests;
  reply(config, null, 'Timeout');
  assert.equal(send('reload').requests.length, 0);
  assert.match(reply(reload, null, 'Invalid YAML').html, /Invalid YAML/);
  assert.equal(send('reload').requests.length, 1);
});

test('live health expires during a pending poll and recovers from receipt time', t => {
  const { send } = browser(t);
  const [request] = send('tick', { now: now + 5000 }).requests;
  assert.equal(send('tick', { now: now + 14999 }).html, '');
  const expired = send('tick', { now: now + 15000 });
  assert.match(expired.html, /last known/);
  assert.deepEqual(expired.requests, []);
  assert.doesNotMatch(send('response', { now: now + 20000, request, data: view }).html, /last known/);
  assert.doesNotMatch(send('draw', { now: now + 34999 }).html, /last known/);
  const resumed = send('visible', { now: now + 35000 });
  assert.match(resumed.html, /Live connection lost/);
  assert.equal(resumed.requests[0].path, 'snapshot');
});

test('actions check freshness even before the first tick after sleep', t => {
  const { send } = browser(t);
  const frame = send('recheck', { service: service.id, now: now + 16000 });
  assert.deepEqual(frame.requests, []);
  assert.match(frame.html, /last known/);
  const editor = browser(t);
  editor.send('navigate', { path: '/services/new' });
  assert.equal(editor.send('submit', { now: now + 16000 }).submit, false);
});

test('late snapshots cannot overwrite recovery or re-enable offline actions', t => {
  const { send, reply } = browser(t);
  const [slow] = send('tick').requests;
  assert.equal(send('tick').requests.length, 0);
  const [newer] = send('visible').requests;
  assert.match(reply(newer, null, 'offline').html, /Live connection lost/);
  assert.match(reply(slow, view).html, /last known/);
  assert.equal(send('recheck', { service: service.id }).requests.length, 0);
  assert.doesNotMatch(reply(send('tick').requests[0], view).html, /Live connection lost/);
});

test('a stale chart reply cannot replace newer evidence or reset the selected range', t => {
  const { send, reply } = browser(t);
  const [old] = send('navigate', { path: detail.route }).requests;
  assert.equal(old.path, `checks/${check.id}/stats`);
  send('range', { range: '720', check: check.id });
  const next = structuredClone(view);
  next.machines[0].services[0].checks[0].last_checked++;
  const [fresh] = reply(send('tick').requests[0], next).requests;
  reply(fresh, parse(JSON.stringify(check.stats)));
  assert.match(reply(old, { windows: [], events: [], hours: [] }).html, /avg 145 ms/);
  send('navigate', { path: '/' });
  const back = send('navigate', { path: detail.route });
  assert.equal(back.requests.length, 0);
  assert.match(back.html, /aria-pressed='true' data-range='720'/);
});

test('management requests are single-flight and their messages stay on the originating visit', t => {
  const { send, reply } = browser(t);
  send('navigate', { path: detail.route });
  const [silence] = send('silence', { seconds: 14400 }).requests;
  assert.equal(silence.path, 'services/lab/cloud/silence');
  assert.equal(Date.parse(JSON.parse(silence.body).until), now + 14400000);
  assert.equal(send('silence').requests.length, 0);
  send('navigate', { path: '/' });
  const completed = reply(silence, {});
  assert.doesNotMatch(completed.html, /Notifications silenced/);
  assert.equal(completed.requests[0].path, 'snapshot');
  const [ack] = send('acknowledge', { id: '17', value: 'false' }).requests;
  assert.deepEqual(JSON.parse(ack.body), { acknowledged: false });
});

test('the dashboard retains a dirty editor until navigation is confirmed', async t => {
  const { send } = browser(t);
  const editor = await newEditor();
  t.after(editor.close);
  const path = '/services/new?machine=lab';
  assert.equal(send('navigate', { path }).edit, path);
  const fields = { path: '/settings', editor: editor.view() };
  const blocked = send('navigate', fields);
  assert.equal(blocked.restore, path);
  assert.match(blocked.prompt, /unsaved/);
  assert.equal(blocked.requests.length, 0);
  assert.match(send('navigate', { ...fields, confirmed: true }).html, /<h1[^>]*>Settings/);
});
