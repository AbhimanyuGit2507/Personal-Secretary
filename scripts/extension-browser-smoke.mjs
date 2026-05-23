#!/usr/bin/env node
/*
 * Automated browser smoke validation for the Chrome MV3 tracker.
 *
 * The script starts a local mock ingestion API, loads the unpacked extension in
 * Chromium via Playwright, configures the real options page, enables tracking,
 * visits pages, flushes queued events through the extension service worker, and
 * asserts privacy/consent behavior.
 */
import http from 'node:http';
import { mkdtemp, rm } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const extensionPath = path.resolve(repoRoot, 'extensions/chrome-behavior-tracker');
const requireFromExtension = createRequire(path.join(extensionPath, 'package.json'));
const apiKey = process.env.EXTENSION_SMOKE_API_KEY || 'smoke-extension-api-key';
const configuredChromiumExecutable = process.env.CHROMIUM_PATH || process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || '';

function checklist() {
  console.log(`Browser smoke checklist:\n1. Load unpacked extension: ${extensionPath}\n2. Open options page, enter the smoke backend URL and a chrome_extension API key.\n3. Save, approve only the backend origin permission, and enable tracking.\n4. Visit https://example.com/?token=secret&keep=yes#fragment and https://github.com.\n5. Verify browser metadata POSTs contain redacted credential params and no fragment.\n6. Pause tracking, visit another page, verify no events are sent, then resume.\n7. Try chrome://settings, file://, about:blank, and password-manager extension URLs; verify nothing is sent.`);
}

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function startMockApi() {
  const requests = [];
  const server = http.createServer(async (req, res) => {
    const headers = {
      'access-control-allow-origin': '*',
      'access-control-allow-headers': 'content-type,x-api-key',
      'access-control-allow-methods': 'POST,OPTIONS',
      'content-type': 'application/json',
    };
    if (req.method === 'OPTIONS') {
      res.writeHead(204, headers);
      res.end();
      return;
    }
    if (req.method === 'POST' && req.url === '/api/v1/events/browser') {
      let body = '';
      for await (const chunk of req) body += chunk;
      requests.push({ headers: req.headers, body: JSON.parse(body) });
      res.writeHead(202, headers);
      res.end('{"accepted":true}');
      return;
    }
    res.writeHead(404, headers);
    res.end('{"error":"not_found"}');
  });
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const address = server.address();
      resolve({
        server,
        requests,
        backendUrl: `http://localhost:${address.port}`,
      });
    });
  });
}

async function loadPlaywright() {
  try {
    return requireFromExtension('playwright');
  } catch (error) {
    console.error(`Playwright is not installed: ${error.message}`);
    checklist();
    process.exit(2);
  }
}

function resolveChromiumExecutable(chromium) {
  const candidates = [
    configuredChromiumExecutable,
    chromium.executablePath?.(),
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
    '/usr/bin/google-chrome',
    '/usr/bin/google-chrome-stable',
    '/snap/bin/chromium',
  ].filter(Boolean);
  return candidates.find((candidate) => existsSync(candidate));
}

async function getExtensionId(context) {
  let [worker] = context.serviceWorkers();
  if (!worker) worker = await context.waitForEvent('serviceworker', { timeout: 10000 });
  const match = worker.url().match(/^chrome-extension:\/\/([^/]+)\//);
  assert(match, `Unable to parse extension id from service worker URL: ${worker.url()}`);
  return match[1];
}

async function flushExtensionQueue(context, extensionId) {
  const worker = context.serviceWorkers().find((item) => item.url().startsWith(`chrome-extension://${extensionId}/`));
  assert(worker, 'Extension service worker not found for queue flush');
  await worker.evaluate(
    () => new Promise((resolve) => {
      chrome.alarms.create('flush-behavior-events', { delayInMinutes: 0.001 });
      setTimeout(resolve, 1000);
    }),
  );
}

async function getExtensionState(context, extensionId) {
  const worker = context.serviceWorkers().find((item) => item.url().startsWith(`chrome-extension://${extensionId}/`));
  assert(worker, 'Extension service worker not found for state read');
  return worker.evaluate(() => chrome.storage.local.get(null));
}

async function resetActiveTabInterval(context, extensionId) {
  const worker = context.serviceWorkers().find((item) => item.url().startsWith(`chrome-extension://${extensionId}/`));
  assert(worker, 'Extension service worker not found for active-tab reset');
  await worker.evaluate(() => chrome.storage.local.set({ activeTab: null, activeStartedAt: null, unsentQueue: [] }));
}

async function waitForRequests(requests, count) {
  const deadline = Date.now() + 10000;
  while (Date.now() < deadline) {
    if (requests.length >= count) return;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`Expected at least ${count} ingestion request(s), saw ${requests.length}`);
}

async function configureOptions(page, backendUrl) {
  await page.goto(page.url(), { waitUntil: 'domcontentloaded' });
  await page.locator('#backendUrl').fill(backendUrl);
  await page.locator('#apiKey').fill(apiKey);
  await page.locator('#trackingEnabled').check();
  await page.locator('#save').click();
  const status = page.locator('#status');
  await status.waitFor({ state: 'visible', timeout: 5000 });
  const text = await status.textContent();
  assert(text?.includes('Tracking enabled'), `Options page did not enable tracking; status was: ${text}`);
}

async function run() {
  assert(existsSync(path.join(extensionPath, 'manifest.json')), `Extension manifest not found at ${extensionPath}`);
  const { chromium } = await loadPlaywright();
  const chromiumExecutable = resolveChromiumExecutable(chromium);
  assert(chromiumExecutable, 'Chromium executable not found; run `npx playwright install chromium` or set CHROMIUM_PATH to a Chromium/Chrome binary');
  const mockApi = await startMockApi();
  const profileDir = await mkdtemp(path.join('/var/tmp', 'personal-secretary-extension-smoke-'));
  let context;
  try {
    context = await chromium.launchPersistentContext(profileDir, {
      headless: true,
      executablePath: chromiumExecutable,
      args: [
        '--headless=new',
        '--no-sandbox',
        '--disable-gpu',
        `--disable-extensions-except=${extensionPath}`,
        `--load-extension=${extensionPath}`,
      ],
    });
    const extensionId = await getExtensionId(context);
    const optionsPage = await context.newPage();
    await optionsPage.goto(`chrome-extension://${extensionId}/src/options.html?smokeAutoGrant=1`);
    await configureOptions(optionsPage, mockApi.backendUrl);

    const stateAfterSave = await getExtensionState(context, extensionId);
    assert(stateAfterSave.trackingEnabled === true, 'Tracking should be enabled after options save');
    assert(stateAfterSave.paused === false, 'Tracking should not be paused after options save');
    assert(stateAfterSave.backendUrl === mockApi.backendUrl, 'Backend URL was not saved');
    assert(stateAfterSave.apiKey === apiKey, 'API key was not saved');
    assert(stateAfterSave.backendOriginPattern === `${mockApi.backendUrl}/*`, 'Backend origin permission pattern was not saved');

    const page = await context.newPage();
    await page.goto('https://example.com/?token=secret&keep=yes#fragment', { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(1200);
    await page.goto('https://github.com/AbhimanyuGit2507/Personal-Secretary', { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(1200);
    await flushExtensionQueue(context, extensionId);
    await waitForRequests(mockApi.requests, 1);

    const firstBatch = mockApi.requests.flatMap((request) => request.body.events || []);
    assert(firstBatch.length >= 1, 'Expected at least one tracked browser event');
    assert(mockApi.requests.every((request) => request.headers['x-api-key'] === apiKey), 'Smoke API key was not sent on ingestion requests');
    assert(firstBatch.some((event) => event.url.includes('token=%5BREDACTED%5D') && event.url.includes('keep=yes')), 'Credential query parameter was not redacted while analytics query parameter was preserved');
    assert(firstBatch.every((event) => !event.url.includes('#fragment')), 'URL fragment leaked into tracked event');
    assert(firstBatch.every((event) => event.privacy_level === 'metadata_only'), 'Tracked events must remain metadata-only');
    await resetActiveTabInterval(context, extensionId);

    await optionsPage.bringToFront();
    await optionsPage.locator('#pause').click();
    await optionsPage.locator('#status').filter({ hasText: 'Tracking paused.' }).waitFor({ timeout: 5000 });
    await flushExtensionQueue(context, extensionId);
    const requestCountAfterPause = mockApi.requests.length;
    await page.bringToFront();
    await page.goto('https://example.org/?token=paused-secret', { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(800);
    await flushExtensionQueue(context, extensionId);
    assert(mockApi.requests.length === requestCountAfterPause, 'Paused tracking should not send new events');

    await optionsPage.bringToFront();
    await optionsPage.locator('#resume').click();
    await optionsPage.locator('#status').filter({ hasText: 'Tracking resumed.' }).waitFor({ timeout: 5000 });
    await flushExtensionQueue(context, extensionId);
    await resetActiveTabInterval(context, extensionId);
    const requestCountAfterResume = mockApi.requests.length;
    const forbiddenPage = await context.newPage();
    await forbiddenPage.goto('about:blank');
    await forbiddenPage.waitForTimeout(500);
    await flushExtensionQueue(context, extensionId);
    assert(mockApi.requests.length === requestCountAfterResume, 'Forbidden about: URL should not send events');
    await forbiddenPage.close();

    await optionsPage.bringToFront();
    await optionsPage.locator('#trackingEnabled').uncheck();
    await optionsPage.locator('#save').click();
    await optionsPage.locator('#status').filter({ hasText: 'Saved. Tracking disabled.' }).waitFor({ timeout: 5000 });
    await flushExtensionQueue(context, extensionId);
    const requestCountAfterDisable = mockApi.requests.length;
    await page.bringToFront();
    await page.goto('https://example.net/?token=disabled-secret', { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(800);
    await flushExtensionQueue(context, extensionId);
    assert(mockApi.requests.length === requestCountAfterDisable, 'Disabled tracking should not send new events');

    console.log('Automated browser extension smoke validation passed.');
  } catch (error) {
    console.error(`Automated browser extension smoke validation failed: ${error.message}`);
    checklist();
    process.exitCode = 1;
  } finally {
    if (context) await context.close();
    await new Promise((resolve) => mockApi.server.close(resolve));
    await rm(profileDir, { recursive: true, force: true });
  }
}

await run();
