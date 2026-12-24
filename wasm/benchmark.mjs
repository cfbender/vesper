import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { dashboard } from './bridge.js';

const bytes = await readFile(new URL('../web/dist/assets/wasm/dashboard.wasm', import.meta.url));
const { instance } = await WebAssembly.instantiate(bytes);
const app = dashboard(instance).openDashboard();
const now = Date.now();
const history = Array.from({ length: 60 }, (_, i) => ({ at: now - (59 - i) * 10000,
  healthy: true, latency_ms: 42, message: 'HTTP 200 OK' }));
const services = Array.from({ length: 100 }, (_, i) => ({ id: `lab/s${i}`, name: `Service ${i}`,
  icon: '', description: '', health: 'healthy', paused: false, maintenance: false, silenced_until: 0,
  source: 'lab.yaml', checks: [{ id: `lab/s${i}/web`, name: 'Web', kind: 'http', health: 'healthy',
    last_checked: now, message: 'OK', failures: 0, successes: 60, history,
    policy: { interval_seconds: 10, timeout_seconds: 5, stale_after_seconds: 60, failure_threshold: 3, recovery_threshold: 2 } }] }));
const data = { generated_at: now, started_at: now, config_revision: 'bench', config_writable: false,
  machines: [{ id: 'lab', name: 'Lab', description: '', site: '', health: 'healthy', services }],
  incidents: [], notifications: [] };
const send = (action, fields) => app.dispatch({ action, now, days: [], ...fields });
const memory = () => instance.exports.memory.buffer.byteLength / 1048576;
const request = send('navigate', { path: '/' }).requests[0];
const start = performance.now();
assert.match(send('response', { request, data }).html, /100 services/);
console.log(`First overview: ${(performance.now() - start).toFixed(1)} ms`);
function measure(label, run) {
  const samples = [];
  for (let i = 0; i < 40; i++) {
    const t = performance.now();
    run(i);
    if (i >= 10) samples.push(performance.now() - t);
  }
  samples.sort((a, b) => a - b);
  console.log(`${label}: median ${samples[15].toFixed(2)} ms, p95 ${samples[28].toFixed(2)} ms, linear memory ${memory()} MiB`);
}
measure('Service navigation', i => assert.ok(send('navigate', { path: `/services/lab/s${i}` }).navigate));
measure('Redraw', () => assert.match(send('draw').html, /Service 39/));
measure('Poll + snapshot', () => assert.match(send('response', { request: send('tick').requests[0], data }).html, /Service 39/));
app.close();
// Linear memory grows in fixed pages. Unlike wall time this is independent of runner load.
assert.ok(memory() <= 4, '100-service dashboard exceeded 4 MiB of Wasm memory');
