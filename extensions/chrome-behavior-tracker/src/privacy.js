export const CREDENTIAL_QUERY_KEYS = new Set([
  'token',
  'access_token',
  'refresh_token',
  'password',
  'passwd',
  'secret',
  'key',
  'api_key',
  'auth',
  'code',
  'session',
  'jwt'
]);

export const FORBIDDEN_SCHEMES = ['chrome:', 'chrome-extension:', 'file:', 'about:', 'edge:', 'brave:', 'opera:'];

function stableUrlHash(value) {
  let hash = 0x811c9dc5;
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(16).padStart(8, '0');
}

export function sanitizeUrl(rawUrl) {
  if (!rawUrl) return null;
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return null;
  }
  if (FORBIDDEN_SCHEMES.includes(parsed.protocol)) return null;
  parsed.hash = '';
  for (const [key] of parsed.searchParams.entries()) {
    if (CREDENTIAL_QUERY_KEYS.has(key.toLowerCase())) {
      parsed.searchParams.set(key, '[REDACTED]');
    }
  }
  return parsed.toString();
}

export function domainFromUrl(rawUrl) {
  try {
    return new URL(rawUrl).hostname.toLowerCase();
  } catch {
    return null;
  }
}

export function eventFromTab(tab, startedAt, endedAt) {
  const url = sanitizeUrl(tab?.url);
  if (!url) return null;
  const start = new Date(startedAt);
  const end = new Date(endedAt);
  const durationSeconds = Math.max(0, Math.round((end.getTime() - start.getTime()) / 1000));
  return {
    external_event_id: `${tab.id || 'tab'}:${start.toISOString()}:${end.toISOString()}:${stableUrlHash(url)}`,
    event_type: 'active_tab',
    started_at: start.toISOString(),
    ended_at: end.toISOString(),
    duration_seconds: durationSeconds,
    title: tab.title || '',
    url,
    domain: domainFromUrl(url),
    privacy_level: 'metadata_only'
  };
}
