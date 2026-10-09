import test from 'node:test';
import assert from 'node:assert/strict';
import { sessionStorage } from '../src/auth/session-storage.ts';

test('desktop persistence uses native storage for restoration, rotation and logout', async () => {
  const values = new Map();
  globalThis.document = { querySelector: () => ({ content: 'https://api.test' }) };
  globalThis.window = { pywebview: { api: {
    session_get: async key => values.get(key) ?? null,
    session_set: async (key, value) => { values.set(key, value); },
    session_remove: async key => { values.delete(key); },
  } } };
  await sessionStorage().setItem('sb-test', 'synthetic');
  assert.equal(await sessionStorage().getItem('sb-test'), 'synthetic');
  await sessionStorage().setItem('sb-test', 'rotated');
  assert.equal(await sessionStorage().getItem('sb-test'), 'rotated');
  await sessionStorage().removeItem('sb-test');
  assert.equal(await sessionStorage().getItem('sb-test'), null);
});

test('ordinary browser preserves sessionStorage', () => {
  globalThis.document = { querySelector: () => null };
  globalThis.window = { sessionStorage: { marker: true } };
  assert.equal(sessionStorage(), window.sessionStorage);
});
