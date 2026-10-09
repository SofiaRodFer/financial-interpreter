import assert from 'node:assert/strict';
import test from 'node:test';
import { apiUrl } from '../src/shared/api-base.ts';

function configure(content) {
  globalThis.document = { querySelector: () => content ? { content } : null };
}

test('local requests stay relative; desktop requests target only the configured HTTPS API', () => {
  configure(null);
  assert.equal(apiUrl('/api/documents'), '/api/documents');
  configure('https://api.example.test');
  assert.equal(apiUrl('/api/documents?offset=2'), 'https://api.example.test/api/documents?offset=2');
  assert.equal(apiUrl('/auth/client-config'), 'https://api.example.test/auth/client-config');
});

test('configuration or paths cannot redirect bearer tokens to another origin', () => {
  configure('https://api.example.test');
  for (const path of ['//evil.test', '/\\evil.test', 'https://evil.test']) {
    assert.throws(() => apiUrl(path));
  }
  for (const base of ['http://api.test', 'https://user:secret@api.test', 'https://api.test/path', 'https://api.test?token=secret']) {
    configure(base);
    assert.throws(() => apiUrl('/api/documents'));
  }
});
