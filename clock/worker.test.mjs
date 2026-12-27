import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash, timingSafeEqual } from 'node:crypto';
import { DatabaseSync } from 'node:sqlite';
import { readFileSync } from 'node:fs';
import worker from './worker.mjs';

crypto.subtle.timingSafeEqual ??= timingSafeEqual;

const scan = 'c'.repeat(64), store = '1'.repeat(64);
function database() {
  const db = new DatabaseSync(':memory:');
  db.exec(readFileSync(new URL('./schema.sql', import.meta.url), 'utf8'));
  return {
    SCAN_SECRET: scan,
    DB: { prepare(sql) {
      const s = db.prepare(sql);
      let args = [];
      return {
        bind(...values) { args = values; return this; },
        first() { return s.get(...args); },
        run() { return {meta: s.run(...args)}; }
      };
    }}
  };
}

function request(env, key, path = '/state', method = 'GET', data) {
  const body = data ? JSON.stringify(data) : undefined;
  return worker.fetch(new Request('https://example.test' + path, {
    method, body, headers: {Authorization: 'Bearer ' + key, 'Content-Length': String(body?.length || 0)}
  }), env);
}

async function dispatch(env, t) {
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(init.redirect, 'manual');
    assert.equal(init.headers.Authorization, 'Bearer ' + scan);
    assert.equal(new URL(url).origin, 'https://tradergpt-cloud.onrender.com');
    calls.push(new URL(url).pathname);
    if (url.endsWith('/pair')) return Response.json({client_hash:createHash('sha256').update(store).digest('hex')});
    return Response.json({slot:1798322400, result:'checked', symbol:'EUR/USD OTC'});
  });
  await worker.scheduled({scheduledTime:Date.now()}, env);
  return calls;
}

test('missing or incorrect scheduler key never starts work', async () => {
  const env = database();
  assert.equal((await request(env, store, '/run', 'POST')).status, 403);
  assert.equal((await request(env, 'bad')).status, 403);
  assert.equal(env.DB.prepare('SELECT * FROM heartbeat').first(), undefined);
});

test('pair exactly once from fixed origin, then run on schedule', async t => {
  const env = database();
  const calls = await dispatch(env,t);
  assert.deepEqual(calls, ['/internal/pair','/internal/scan']);
  const heartbeat = env.DB.prepare('SELECT * FROM heartbeat').first();
  assert.equal(heartbeat.kind, 'scheduled');
  assert.equal(heartbeat.result, 'checked');
  assert.equal((await request(env, scan, '/run','POST')).status, 200);
  assert.equal(calls.join(','), '/internal/pair,/internal/scan,/internal/scan');
  assert.equal((await request(env, scan)).status, 403);
  assert.deepEqual(await (await request(env, store)).json(), {revision:0,ciphertext:null});
});

test('opaque, conditional state writes', async t => {
  const env = database();
  await dispatch(env,t);
  const data = {revision:0,ciphertext:'x'.repeat(100)};
  const write = payload => request(env, store, '/state', 'PUT', payload);
  assert.equal((await write({revision:0,ciphertext:'bad'})).status, 400);
  assert.equal((await write(data)).status, 200);
  assert.equal((await write(data)).status, 409);
  assert.deepEqual(await (await request(env, store)).json(), {...data,revision:1});
});
