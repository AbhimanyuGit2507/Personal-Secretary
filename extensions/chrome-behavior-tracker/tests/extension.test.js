import { beforeEach, describe, expect, test, vi } from 'vitest';
import manifest from '../manifest.json' assert { type: 'json' };
import { sendBatch } from '../src/apiClient.js';
import { closeActiveTabInterval, flushQueue, activateTab } from '../src/background.js';
import { originPatternFromUrl, requestBackendPermission } from '../src/options.js';
import { eventFromTab, sanitizeUrl } from '../src/privacy.js';
import { loadState } from '../src/storage.js';

function listener() {
  return { addListener: vi.fn() };
}

function fakeChrome(initial = {}) {
  const data = { ...initial };
  return {
    storage: {
      local: {
        get: vi.fn(async (keys) => Object.fromEntries(keys.map((key) => [key, data[key]]).filter(([, value]) => value !== undefined))),
        set: vi.fn(async (partial) => Object.assign(data, partial))
      }
    },
    permissions: { request: vi.fn(async () => true) },
    runtime: { onInstalled: listener() },
    alarms: { create: vi.fn(), onAlarm: listener() },
    tabs: { query: vi.fn(async () => []), onActivated: listener(), onUpdated: listener() },
    windows: { WINDOW_ID_NONE: -1, onFocusChanged: listener() },
    idle: { onStateChanged: listener() },
    __data: data
  };
}

globalThis.chrome = fakeChrome();

describe('manifest permissions', () => {
  test('contains only approved required and optional permissions', () => {
    expect(manifest.permissions.sort()).toEqual(['alarms', 'idle', 'storage', 'tabs']);
    expect(manifest.optional_host_permissions.sort()).toEqual(['http://localhost:*/*', 'https://*/*']);
    expect(JSON.stringify(manifest)).not.toContain('scripting');
    expect(JSON.stringify(manifest)).not.toContain('clipboardRead');
  });
});

describe('privacy filtering', () => {
  test('redacts credential-like params and removes fragments', () => {
    expect(sanitizeUrl('https://Example.com/a?token=secret&keep=yes#frag')).toBe('https://example.com/a?token=%5BREDACTED%5D&keep=yes');
  });

  test('rejects forbidden schemes', () => {
    expect(sanitizeUrl('chrome://settings')).toBeNull();
    expect(sanitizeUrl('file:///tmp/a')).toBeNull();
  });
});

describe('tracking state and storage', () => {
  beforeEach(() => {
    globalThis.chrome = fakeChrome();
  });

  test('tracking disabled sends nothing', async () => {
    const tab = { id: 1, url: 'https://example.com', title: 'Example' };
    expect(await activateTab(tab, { chromeApi: globalThis.chrome })).toBeNull();
    expect((await loadState(globalThis.chrome)).unsentQueue).toEqual([]);
  });

  test('enable pause resume decisions are respected', async () => {
    expect(await activateTab({ id: 1, url: 'https://example.com', title: 'A' }, { chromeApi: fakeChrome({ trackingEnabled: true, paused: true, backendUrl: 'http://localhost:8000', apiKey: 'key' }) })).toBeNull();
    const enabledChrome = fakeChrome({ trackingEnabled: true, paused: false, backendUrl: 'http://localhost:8000', apiKey: 'key' });
    await activateTab({ id: 1, url: 'https://example.com', title: 'A' }, { now: new Date('2025-01-01T00:00:00Z'), chromeApi: enabledChrome });
    expect(enabledChrome.__data.activeTab.url).toBe('https://example.com');
  });

  test('MV3 storage survives simulated restart', async () => {
    const chromeApi = fakeChrome({ trackingEnabled: true, backendUrl: 'http://localhost:8000', apiKey: 'key' });
    await activateTab({ id: 1, url: 'https://example.com', title: 'A' }, { now: new Date('2025-01-01T00:00:00Z'), chromeApi });
    const restarted = fakeChrome(chromeApi.__data);
    const event = await closeActiveTabInterval({ state: await loadState(restarted), now: new Date('2025-01-01T00:10:00Z'), chromeApi: restarted });
    expect(event.duration_seconds).toBe(600);
    expect(restarted.__data.unsentQueue).toHaveLength(1);
  });

  test('sanitized events are batched and retried', async () => {
    const chromeApi = fakeChrome({ trackingEnabled: true, backendUrl: 'http://localhost:8000', apiKey: 'key', unsentQueue: [eventFromTab({ id: 1, url: 'https://e.com?token=x', title: 'E' }, '2025-01-01T00:00:00Z', '2025-01-01T00:01:00Z')] });
    const fail = vi.fn(async () => ({ ok: false, status: 500 }));
    expect((await flushQueue({ chromeApi, fetchImpl: fail })).remaining).toBe(1);
    const ok = vi.fn(async () => ({ ok: true, status: 202 }));
    expect((await flushQueue({ chromeApi, fetchImpl: ok })).remaining).toBe(0);
    expect(ok.mock.calls[0][1].body).toContain('%5BREDACTED%5D');
  });

  test('paused or disabled tracking does not flush queued events', async () => {
    const queuedEvent = eventFromTab({ id: 1, url: 'https://e.com', title: 'E' }, '2025-01-01T00:00:00Z', '2025-01-01T00:01:00Z');
    const fetchImpl = vi.fn(async () => ({ ok: true, status: 202 }));

    const pausedChrome = fakeChrome({ trackingEnabled: true, paused: true, backendUrl: 'http://localhost:8000', apiKey: 'key', unsentQueue: [queuedEvent] });
    expect((await flushQueue({ chromeApi: pausedChrome, fetchImpl })).remaining).toBe(1);

    const disabledChrome = fakeChrome({ trackingEnabled: false, paused: false, backendUrl: 'http://localhost:8000', apiKey: 'key', unsentQueue: [queuedEvent] });
    expect((await flushQueue({ chromeApi: disabledChrome, fetchImpl })).remaining).toBe(1);
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  test('external event ids stay within backend contract for long URLs', () => {
    const longUrl = `https://example.com/${'a'.repeat(400)}?token=secret&keep=yes`;
    const event = eventFromTab({ id: 7, url: longUrl, title: 'Long URL' }, '2025-01-01T00:00:00Z', '2025-01-01T00:01:00Z');

    expect(event.external_event_id.length).toBeLessThanOrEqual(255);
    expect(event.external_event_id).not.toContain('token');
  });
});

describe('API and permission helpers', () => {
  test('requests exact backend-origin permission', async () => {
    expect(originPatternFromUrl('http://localhost:8000/path')).toBe('http://localhost:8000/*');
    const chromeApi = fakeChrome();
    await requestBackendPermission('https://api.example.test/v1', chromeApi);
    expect(chromeApi.permissions.request).toHaveBeenCalledWith({ origins: ['https://api.example.test/*'] });
  });

  test('sends browser batch to backend endpoint', async () => {
    const fetchImpl = vi.fn(async () => ({ ok: true, status: 202 }));
    await sendBatch({ backendUrl: 'http://localhost:8000/', apiKey: 'key', events: [{ event_type: 'active_tab' }], fetchImpl });
    expect(fetchImpl.mock.calls[0][0]).toBe('http://localhost:8000/api/v1/events/browser');
    expect(fetchImpl.mock.calls[0][1].headers['X-API-Key']).toBe('key');
  });
});
