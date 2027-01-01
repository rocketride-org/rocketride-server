import assert from 'node:assert/strict';
import test from 'node:test';

import { REDACTED, redactPayload } from './debugRedact.ts';

const KEY = `rr_${'a'.repeat(32)}`;

test('a login payload loses its key and keeps the rest, and the payload itself is untouched', () => {
	const payload = { user: { userToken: KEY, userId: 'u-1', teams: [{ id: 't-1' }] } };
	assert.deepEqual(redactPayload(payload), { user: { userToken: REDACTED, userId: 'u-1', teams: [{ id: 't-1' }] } });
	assert.equal(payload.user.userToken, KEY);
});

test('a key is found by its value under any name, inside text and lists; a run id under `token` stays', () => {
	const shown = JSON.stringify(redactPayload({ token: KEY, note: `use ${KEY} now`, list: [KEY], header: 'Bearer abcdefgh12345678' }));
	assert.ok(!shown.includes(KEY) && !shown.includes('abcdefgh12345678'), shown);
	assert.deepEqual(redactPayload({ token: 'ctl-42', author: 'ada' }), { token: 'ctl-42', author: 'ada' });
});

test('named secrets go whatever they look like; empty ones and non-strings stay', () => {
	assert.deepEqual(redactPayload({ apikey: 'x', client_secret: 'y', password: '', auth: true }), {
		apikey: REDACTED,
		client_secret: REDACTED,
		password: '',
		auth: true,
	});
});

test('cycles end at the redacted copy, and binary data and dates pass through', () => {
	const bytes = new Uint8Array([1, 2]);
	const when = new Date(0);
	const loop: Record<string, unknown> = { userToken: KEY, bytes, when };
	loop.self = loop;
	const out = redactPayload(loop) as Record<string, unknown>;
	assert.equal(out.self, out);
	assert.equal(out.userToken, REDACTED);
	assert.equal(out.bytes, bytes);
	assert.equal(out.when, when);
	assert.equal(redactPayload(undefined), undefined);
});

test('a named secret inside JSON kept as text goes, nested JSON and a cut-off value included; the rest of the text stays', () => {
	const file = JSON.stringify({ password: 'hunter "2" \\', empty: '', user: 'ada', inner: JSON.stringify({ apiKey: 'plain-key', port: 5 }) }, null, 2);
	const payload = { path: 'a.json', text: file };
	const shown = (redactPayload(payload) as { text: string }).text;
	assert.ok(!shown.includes('hunter') && !shown.includes('plain-key'), shown);
	assert.deepEqual(JSON.parse(shown), { password: REDACTED, empty: '', user: 'ada', inner: JSON.stringify({ apiKey: REDACTED, port: 5 }) });
	assert.equal(payload.text, file);
	assert.equal(redactPayload('{"password":"","user":"ada"}'), '{"password":"","user":"ada"}');
	const escaped = String.raw`{"\u0070assword":"plain","\u0070ort":"5"}`;
	assert.equal(redactPayload(escaped), escaped.replace('plain', REDACTED));
	assert.ok(!JSON.stringify(redactPayload(JSON.stringify({ body: escaped }))).includes('plain'));
	const spaced = JSON.stringify({ body: JSON.stringify({ body: '{"password"\t:\n "plain"}' }) });
	assert.equal(redactPayload(spaced), spaced.replace('plain', REDACTED));
	assert.equal(redactPayload('{"password":"hunt'), `{"password":"${REDACTED}`);
});

test('an error is shown as its fields without the key they quote, and the error itself is untouched', () => {
	const err = Object.assign(new Error(`Rejected ${KEY}`), { apiKey: 'x', code: 401 });
	Object.defineProperty(err, 'cause', { value: new Error(`Bad ${KEY}`) });
	const out = redactPayload({ error: err }) as { error: Record<string, unknown> };
	assert.ok(!JSON.stringify(out).includes(KEY), JSON.stringify(out));
	assert.equal(out.error.message, `Rejected rr_${REDACTED}`);
	assert.equal((out.error.cause as Record<string, unknown>).message, `Bad rr_${REDACTED}`);
	assert.deepEqual([out.error.name, out.error.apiKey, out.error.code], ['Error', REDACTED, 401]);
	assert.ok(err.message.includes(KEY));
});

test('an API key header goes, in an object and in JSON text, and so does a short credential after its scheme', () => {
	const headers = { 'x-api-key': 'plain', 'Api-Key': 'plain', 'Proxy-Authorization': 'Basic dTpw', accept: '*/*' };
	const safe = { 'x-api-key': REDACTED, 'Api-Key': REDACTED, 'Proxy-Authorization': REDACTED, accept: '*/*' };
	assert.deepEqual(redactPayload({ headers }), { headers: safe });
	assert.equal(redactPayload(JSON.stringify({ headers })), JSON.stringify({ headers: safe }));
	assert.equal(redactPayload('GET / with Authorization: Basic dTpw and more'), `GET / with Authorization: Basic ${REDACTED} and more`);
	assert.deepEqual(redactPayload({ header: 'Basic dTpw', other: 'Bearer abc' }), { header: `Basic ${REDACTED}`, other: `Bearer ${REDACTED}` });
	assert.equal(redactPayload('the Basic plan is on'), 'the Basic plan is on');
});

test("a saved Agent Connection's secrets go whatever each is called, as an object and as JSON text", () => {
	const saved = { op: 'client.request', params: { command: 'rrext_credential', secretFields: { secretAccessKey: 'wJalrXUtnFEMI', sessionToken: 'FwoGZXIvYXdz', port: 5432, nested: { anything: 'botSecretValue' } }, name: 'S3' } };
	assert.deepEqual(redactPayload(saved), {
		op: 'client.request',
		params: { command: 'rrext_credential', secretFields: { secretAccessKey: REDACTED, sessionToken: REDACTED, port: 5432, nested: { anything: REDACTED } }, name: 'S3' },
	});
	assert.equal(saved.params.secretFields.secretAccessKey, 'wJalrXUtnFEMI');

	const text = JSON.stringify(saved, null, 2);
	const shown = redactPayload({ body: text }) as { body: string };
	for (const secret of ['wJalrXUtnFEMI', 'FwoGZXIvYXdz', 'botSecretValue']) assert.ok(!shown.body.includes(secret), shown.body);
	assert.deepEqual(JSON.parse(shown.body), redactPayload(saved));
	// Inside JSON that is itself a string, and after the sealed object the text reads on
	const nested = JSON.stringify({ body: JSON.stringify({ secretFields: { botToken: 'xoxb-1', list: ['a', ''] }, password: 'p', user: 'ada' }) });
	assert.deepEqual(JSON.parse(JSON.parse(redactPayload(nested) as string).body), { secretFields: { botToken: REDACTED, list: [REDACTED, ''] }, password: REDACTED, user: 'ada' });
});

test('secret names are read as words: environment names, dotted and camelCase ones; counts and a run id stay', () => {
	const named = { OPENAI_API_KEY: 'sk-1', DB_PASSWORD: 'p', 'openai.api-key': 'k', sslpassword: 's', connection_string: 'c', bearerToken: 'b', apiToken: 'a' };
	assert.deepEqual(redactPayload(named), Object.fromEntries(Object.keys(named).map((key) => [key, REDACTED])));
	const kept = { token: 'ctl-42', max_tokens: '4096', tokenizer: 'cl100k', secretary: 'ada', author: 'ada' };
	assert.deepEqual(redactPayload(kept), kept);
	assert.equal(redactPayload('{"OPENAI_API_KEY":"sk-1","token":"ctl-42"}'), `{"OPENAI_API_KEY":"${REDACTED}","token":"ctl-42"}`);
});
