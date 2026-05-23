import { sendBatch } from './apiClient.js';
import { eventFromTab } from './privacy.js';
import { enqueueEvents, loadState, replaceQueue, saveState } from './storage.js';

const FLUSH_ALARM = 'flush-behavior-events';
const FLUSH_BATCH_SIZE = 25;

export function canTrack(state) {
  return Boolean(state.trackingEnabled && !state.paused && state.backendUrl && state.apiKey);
}

export async function closeActiveTabInterval({ state, now = new Date(), chromeApi = globalThis.chrome }) {
  if (!state.activeTab || !state.activeStartedAt) return null;
  const event = eventFromTab(state.activeTab, state.activeStartedAt, now.toISOString());
  await saveState({ activeTab: null, activeStartedAt: null }, chromeApi);
  if (event) await enqueueEvents([event], chromeApi);
  return event;
}

export async function activateTab(tab, { now = new Date(), chromeApi = globalThis.chrome } = {}) {
  const state = await loadState(chromeApi);
  if (!canTrack(state)) return null;
  await closeActiveTabInterval({ state, now, chromeApi });
  const nowIso = now.toISOString();
  if (!eventFromTab(tab, nowIso, nowIso)) return null;
  await saveState({ activeTab: { id: tab.id, url: tab.url, title: tab.title || '' }, activeStartedAt: nowIso }, chromeApi);
  return tab;
}

export async function flushQueue({ chromeApi = globalThis.chrome, fetchImpl = globalThis.fetch } = {}) {
  const state = await loadState(chromeApi);
  if (!canTrack(state) || state.unsentQueue.length === 0) return { attempted: 0, remaining: state.unsentQueue.length };
  const batch = state.unsentQueue.slice(0, FLUSH_BATCH_SIZE);
  const result = await sendBatch({ backendUrl: state.backendUrl, apiKey: state.apiKey, events: batch, fetchImpl });
  if (result.sent || !result.retry) {
    const remaining = state.unsentQueue.slice(batch.length);
    await replaceQueue(remaining, chromeApi);
    return { attempted: batch.length, remaining: remaining.length };
  }
  return { attempted: batch.length, remaining: state.unsentQueue.length };
}

async function queryActiveTab(chromeApi) {
  const tabs = await chromeApi.tabs.query({ active: true, currentWindow: true });
  return tabs[0] || null;
}

export function installListeners(chromeApi = globalThis.chrome) {
  if (!chromeApi?.tabs?.onActivated) return;
  chromeApi.runtime.onInstalled.addListener(() => {
    chromeApi.alarms.create(FLUSH_ALARM, { periodInMinutes: 1 });
  });
  chromeApi.tabs.onActivated.addListener(async () => {
    const tab = await queryActiveTab(chromeApi);
    if (tab) await activateTab(tab, { chromeApi });
  });
  chromeApi.tabs.onUpdated.addListener(async (_tabId, changeInfo, tab) => {
    if (changeInfo.url || changeInfo.title || changeInfo.status === 'complete') {
      await activateTab(tab, { chromeApi });
    }
  });
  chromeApi.windows.onFocusChanged.addListener(async (windowId) => {
    const state = await loadState(chromeApi);
    if (windowId === chromeApi.windows.WINDOW_ID_NONE) {
      await closeActiveTabInterval({ state, chromeApi });
      return;
    }
    const tab = await queryActiveTab(chromeApi);
    if (tab) await activateTab(tab, { chromeApi });
  });
  chromeApi.idle.onStateChanged.addListener(async (idleState) => {
    if (idleState !== 'active') {
      const state = await loadState(chromeApi);
      await closeActiveTabInterval({ state, chromeApi });
    } else {
      const tab = await queryActiveTab(chromeApi);
      if (tab) await activateTab(tab, { chromeApi });
    }
  });
  chromeApi.alarms.onAlarm.addListener(async (alarm) => {
    if (alarm.name === FLUSH_ALARM) await flushQueue({ chromeApi });
  });
}

installListeners();

