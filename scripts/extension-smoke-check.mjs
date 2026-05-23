#!/usr/bin/env node
import { readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const scriptDir = dirname(fileURLToPath(import.meta.url));
const root = resolve(scriptDir, '..');
const extensionDir = resolve(root, 'extensions/chrome-behavior-tracker');
const manifest = JSON.parse(await readFile(resolve(extensionDir, 'manifest.json'), 'utf8'));
const background = await readFile(resolve(extensionDir, 'src/background.js'), 'utf8');
const privacy = await readFile(resolve(extensionDir, 'src/privacy.js'), 'utf8');
const options = await readFile(resolve(extensionDir, 'src/options.js'), 'utf8');

function assert(condition, message) {
  if (!condition) {
    throw new Error(message);
  }
}

const requiredPermissions = ['alarms', 'idle', 'storage', 'tabs'];
assert(JSON.stringify([...manifest.permissions].sort()) === JSON.stringify(requiredPermissions), 'manifest required permissions changed');
assert(JSON.stringify([...manifest.optional_host_permissions].sort()) === JSON.stringify(['http://localhost:*/*', 'https://*/*']), 'manifest optional host permissions changed');
assert(!JSON.stringify(manifest).includes('scripting'), 'scripting permission is not allowed');
assert(!JSON.stringify(manifest).includes('clipboardRead'), 'clipboard permission is not allowed');
assert(!JSON.stringify(manifest).includes('desktopCapture'), 'desktop capture permission is not allowed');
assert(options.includes('chromeApi.permissions.request({ origins: [origin] })'), 'options page must request exact backend origin permission');
assert(background.includes('trackingEnabled') && background.includes('paused'), 'background worker must enforce enable/pause state');
assert(privacy.includes('CREDENTIAL_QUERY_KEYS') && privacy.includes('parsed.hash ='), 'privacy sanitizer must redact credential-like query params and fragments');
assert(privacy.includes('chrome:') && privacy.includes('file:') && privacy.includes('about:'), 'privacy sanitizer must reject forbidden schemes');

console.log('Deterministic extension smoke checks passed.');
console.log('');
console.log('Browser smoke checklist (run when Chromium UI automation is available):');
console.log(`1. Open chrome://extensions, enable Developer mode, and Load unpacked: ${extensionDir}`);
console.log('2. Open the extension options page, enter backend URL (for example http://localhost:8000) and a chrome_extension API key.');
console.log('3. Click "Save and request backend permission", approve only the backend origin, then enable tracking.');
console.log('4. Visit https://example.com/?token=secret&keep=yes#fragment and https://github.com for at least a few seconds.');
console.log('5. Verify POST /api/v1/events/browser receives only URL/title/domain/duration metadata, with credential-like params redacted and fragments removed.');
console.log('6. Pause tracking, visit another page, and verify no event is sent until resume.');
console.log('7. Disable tracking and try chrome://settings, file://, about:blank, and password-manager extension URLs; verify nothing is enqueued or sent.');
