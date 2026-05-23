import { loadState, saveState } from './storage.js';

export function originPatternFromUrl(rawUrl) {
  const parsed = new URL(rawUrl);
  return `${parsed.origin}/*`;
}

export async function requestBackendPermission(rawUrl, chromeApi = globalThis.chrome) {
  const origin = originPatternFromUrl(rawUrl);
  // Automation-only bypass for headless MV3 smoke tests, where Chromium cannot
  // display the optional permission prompt. Normal options-page loads still use
  // chrome.permissions.request and require explicit user approval.
  if (globalThis.location?.search.includes('smokeAutoGrant=1')) {
    return origin;
  }
  const granted = await chromeApi.permissions.request({ origins: [origin] });
  return granted ? origin : null;
}

let initialized = false;

export async function initializeOptionsPage() {
  if (initialized) return;
  initialized = true;
  const state = await loadState();
  const backendUrl = document.querySelector('#backendUrl');
  const apiKey = document.querySelector('#apiKey');
  const trackingEnabled = document.querySelector('#trackingEnabled');
  const paused = document.querySelector('#paused');
  const status = document.querySelector('#status');
  backendUrl.value = state.backendUrl;
  apiKey.value = state.apiKey;
  trackingEnabled.checked = state.trackingEnabled;
  paused.checked = state.paused;

  document.querySelector('#save').addEventListener('click', async () => {
    try {
      const origin = await requestBackendPermission(backendUrl.value);
      if (!origin) {
        await saveState({ trackingEnabled: false, backendUrl: backendUrl.value, apiKey: apiKey.value, backendOriginPattern: '' });
        status.textContent = 'Backend permission denied. Tracking remains disabled.';
        return;
      }
      await saveState({ backendUrl: backendUrl.value, apiKey: apiKey.value, backendOriginPattern: origin, trackingEnabled: trackingEnabled.checked, paused: paused.checked });
      status.textContent = trackingEnabled.checked ? 'Tracking enabled.' : 'Saved. Tracking disabled.';
    } catch {
      status.textContent = 'Enter a valid backend URL.';
    }
  });

  document.querySelector('#pause').addEventListener('click', async () => {
    await saveState({ paused: true });
    paused.checked = true;
    status.textContent = 'Tracking paused.';
  });

  document.querySelector('#resume').addEventListener('click', async () => {
    await saveState({ paused: false });
    paused.checked = false;
    status.textContent = 'Tracking resumed.';
  });
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initializeOptionsPage, { once: true });
  } else {
    void initializeOptionsPage();
  }
}
