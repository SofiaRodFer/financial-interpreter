import assert from 'node:assert/strict';
import test from 'node:test';
import { apiFetch } from '../src/shared/api-fetch.ts';
import { setApiAccessTokenProvider } from '../src/shared/api-access.ts';

test('financial and document transport target the configured API with the current session', async () => {
  globalThis.document = { querySelector: () => ({ content: 'https://api.example.test' }) };
  let token = 'synthetic-initial';
  setApiAccessTokenProvider(async () => token);
  const seen = [];
  globalThis.fetch = async (url, init) => { seen.push({ url, init }); return new Response('{}'); };
  const form = new FormData(); form.append('file', new Blob(['synthetic']), 'example.txt');
  await apiFetch('/api/transactions', { method: 'POST', body: form, headers: { Authorization: 'untrusted' } });
  assert.equal(seen[0].url, 'https://api.example.test/api/transactions');
  assert.equal(seen[0].init.headers.get('Authorization'), 'Bearer synthetic-initial');
  assert.equal(seen[0].init.headers.has('Content-Type'), false);
  assert.equal(seen[0].init.body, form);
  assert.equal(seen[0].init.redirect, 'error');
  assert.equal(seen[0].init.credentials, 'omit');
  token = 'synthetic-renewed';
  await apiFetch('/api/documents');
  assert.equal(seen[1].init.headers.get('Authorization'), 'Bearer synthetic-renewed');
  setApiAccessTokenProvider(null);
  await assert.rejects(apiFetch('/api/transactions'), /sessão expirou/);
  assert.equal(seen.length, 2);
  await assert.rejects(apiFetch('//another-origin.test'), /inválido/);
  assert.equal(seen.length, 2);
});
