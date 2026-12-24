import assert from 'node:assert/strict';
import { chromium } from 'playwright-core';

const upstream = process.argv[2];
assert.match(upstream, /^http:\/\/127\.0\.0\.1:\d+$/);
const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN });

async function exercise(path, description) {
  const page = await browser.newPage({ viewport: { width: 1180, height: 800 } });
  page.setDefaultTimeout(10000);
  const errors = [];
  let disconnected = false;
  page.on('pageerror', error => errors.push(error.message));
  // Stand in for the authenticated HTTPS proxy, retaining the browser's Origin and the daemon's CSP.
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== 'https://dashboard.test') return route.abort();
    if (disconnected && url.pathname === '/api/snapshot') return route.abort();
    const response = await route.fetch({ url: upstream + url.pathname + url.search, maxRedirects: 0 });
    if (!response.ok()) errors.push(`${url.pathname}: ${response.status()}`);
    await route.fulfill({ response });
  });
  const button = name => page.getByRole('button', { name, exact: true });
  const link = name => page.getByRole('link', { name, exact: true });
  const layout = [];
  async function measure() {
    layout.push(await page.evaluate(() => {
      const title = document.querySelector('h1');
      const { x, y, height } = title.getBoundingClientRect();
      return [title.textContent.trim(), x, y + scrollY, height, getComputedStyle(title).fontSize];
    }));
  }
  try {
    const response = await page.goto(`https://dashboard.test${path}`);
    assert.equal(response.headers()['content-security-policy'].includes('wasm-unsafe-eval'), path === '/wasm/');
    const service = page.locator('a[href$="/services/lab/photos"]').first();
    await service.waitFor();
    assert.equal(await page.evaluate(() => performance.getEntriesByType('resource').some(e => e.name.endsWith('/dashboard.wasm'))), path === '/wasm/');
    await measure();
    await service.click();
    await button('30 days').click();
    assert.equal(await button('30 days').getAttribute('aria-pressed'), 'true');
    assert.ok(await button('Recheck now').isDisabled());
    await measure();
    const refresh = () => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    disconnected = true;
    await refresh();
    await page.locator('footer').getByText(/Disconnected/).waitFor();
    assert.equal(await page.locator('h1').innerText(), 'Photos');
    disconnected = false;
    await refresh();
    await page.locator('footer').getByText(/Live/).waitFor();
    assert.equal(await button('30 days').getAttribute('aria-pressed'), 'true');
    await button('Silence').click();
    await button('Resume notifications').click();
    await button('Silence').waitFor();
    await link('Edit service').click();
    const field = page.getByLabel('Description', { exact: true });
    await field.fill(description);
    await button('Save paused').click();
    await link('Edit service').click();
    assert.equal(await field.inputValue(), description);
    await link('Settings').click();
    await page.locator('summary').filter({ hasText: 'Channel kinds' }).click();
    await page.locator('summary').filter({ hasText: 'Channel kinds (109)' }).waitFor();
    await measure();
    await page.setViewportSize({ width: 390, height: 844 });
    await link('Overview').click();
    await service.waitFor();
    await measure();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.deepEqual(errors, []);
    console.log(description, layout);
    return layout;
  } catch (error) {
    console.error(errors, (await page.locator('body').innerText()).slice(0, 1500));
    throw error;
  } finally {
    await page.close();
  }
}

try {
  const react = await exercise('/', 'Saved by React');
  const blood = await exercise('/wasm/', 'Saved by Blood');
  assert.deepEqual(blood, react);
} finally {
  await browser.close();
}
