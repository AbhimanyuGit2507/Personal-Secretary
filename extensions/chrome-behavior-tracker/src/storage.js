export const DEFAULT_STATE = Object.freeze({
  trackingEnabled: false,
  paused: false,
  backendUrl: '',
  backendOriginPattern: '',
  apiKey: '',
  activeTab: null,
  activeStartedAt: null,
  unsentQueue: []
});

export async function loadState(chromeApi = globalThis.chrome) {
  const stored = await chromeApi.storage.local.get(Object.keys(DEFAULT_STATE));
  return { ...DEFAULT_STATE, ...stored };
}

export async function saveState(partial, chromeApi = globalThis.chrome) {
  await chromeApi.storage.local.set(partial);
}

export async function enqueueEvents(events, chromeApi = globalThis.chrome) {
  if (events.length === 0) return [];
  const state = await loadState(chromeApi);
  const unsentQueue = [...state.unsentQueue, ...events];
  await saveState({ unsentQueue }, chromeApi);
  return unsentQueue;
}

export async function replaceQueue(unsentQueue, chromeApi = globalThis.chrome) {
  await saveState({ unsentQueue }, chromeApi);
}
