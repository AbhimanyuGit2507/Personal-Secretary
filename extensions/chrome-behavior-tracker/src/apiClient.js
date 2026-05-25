export function normalizeBackendUrl(url) {
  return String(url || '').replace(/\/+$/, '');
}

export async function sendBatch({ backendUrl, apiKey, events, fetchImpl = globalThis.fetch }) {
  if (!backendUrl || !apiKey || events.length === 0) return { sent: false, retry: false };
  const response = await fetchImpl(`${normalizeBackendUrl(backendUrl)}/api/v1/events/browser`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-API-Key': apiKey
    },
    body: JSON.stringify({ events })
  });
  if (response.ok) return { sent: true, retry: false };
  if (response.status >= 500 || response.status === 429) return { sent: false, retry: true };
  return { sent: false, retry: false };
}
