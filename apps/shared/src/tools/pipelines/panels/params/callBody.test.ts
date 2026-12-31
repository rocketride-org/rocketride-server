// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the HTTP call example's body: the lanes a source
 * accepts are its service's declared `_source` lanes narrowed by what the
 * pipeline reads from it, and the body is the first accepted one in the
 * stable order (JSON, text, a question, a file upload, image, audio, video),
 * with a note saying which. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { acceptedLanes, callBodyOf, declaredSourceLanes, pipeAddressLanes, sourceInputLanes, wiredSourceLanes } from './callBody';

/** The webhook's declaration, as its services file spells it. */
const WEBHOOK = { lanes: { _source: ['tags', 'text', 'json', 'audio', 'video', 'image', 'questions'] } };

describe('declaredSourceLanes', () => {
	it('reads the service lanes on _source, in order', () => {
		assert.deepEqual(declaredSourceLanes(WEBHOOK), ['tags', 'text', 'json', 'audio', 'video', 'image', 'questions']);
		assert.deepEqual(declaredSourceLanes({ lanes: { _source: ['questions'] } }), ['questions']);
	});

	it('is empty for no service, no lane map, an empty declaration or non-lane entries', () => {
		assert.deepEqual(declaredSourceLanes(undefined), []);
		assert.deepEqual(declaredSourceLanes({ title: 'x' }), []);
		assert.deepEqual(declaredSourceLanes({ lanes: { _source: [] } }), []);
		assert.deepEqual(declaredSourceLanes({ lanes: { _source: ['', 3, null] } }), []);
	});
});

describe('wiredSourceLanes', () => {
	it('lists the lanes components read from the source, each once, in first-seen order', () => {
		const components = [{ input: [{ lane: 'json', from: 'webhook_1' }] }, { input: [{ lane: 'text', from: 'other_1' }, { lane: 'json', from: 'webhook_1' }, { lane: 'tags', from: 'webhook_1' }] }, null, {}];
		assert.deepEqual(wiredSourceLanes('webhook_1', components), ['json', 'tags']);
		assert.deepEqual(wiredSourceLanes('nobody', components), []);
	});
});

describe('acceptedLanes', () => {
	it('narrows the declaration to the lanes something reads, in the declaration order', () => {
		assert.deepEqual(acceptedLanes(['tags', 'text', 'json'], ['json', 'text']), ['text', 'json']);
	});

	it('keeps the declaration when nothing is read, or the reads miss it', () => {
		assert.deepEqual(acceptedLanes(['tags', 'json'], []), ['tags', 'json']);
		assert.deepEqual(acceptedLanes(['tags', 'json'], undefined), ['tags', 'json']);
		assert.deepEqual(acceptedLanes(['json'], ['documents']), ['json']);
	});

	it('takes what is read when the declaration is unknown', () => {
		assert.deepEqual(acceptedLanes(undefined, ['text']), ['text']);
		assert.deepEqual(acceptedLanes([], []), []);
	});
});

describe('sourceInputLanes', () => {
	it('is a JSON-only webhook pipeline: the declaration narrowed to the json wiring', () => {
		assert.deepEqual(sourceInputLanes(WEBHOOK, 'webhook_1', [{ input: [{ lane: 'json', from: 'webhook_1' }] }]), ['json']);
	});
});

describe('pipeAddressLanes', () => {
	const services = { 'rocketride.webhook': { classType: ['source'], ...WEBHOOK }, 'rocketride.chat': { classType: ['source'], lanes: { _source: ['questions'] } }, 'rocketride.llm': { classType: ['llm'] } };
	const wired = [{ id: 'llm_1', provider: 'rocketride.llm', config: {}, input: [{ lane: 'json', from: 'webhook_1' }] }];

	it('reads the default source the pipeline names', () => {
		const pipeline = { source: 'webhook_1', components: [{ id: 'webhook_1', provider: 'rocketride.webhook' }, { id: 'chat_1', provider: 'rocketride.chat' }, ...wired] };
		assert.deepEqual(pipeAddressLanes(pipeline, services), ['json']);
	});

	it('reads the source the server starts a call without one at: the one marked, else the one that declares no mode setting', () => {
		assert.deepEqual(pipeAddressLanes({ components: [{ id: 'mine_1', provider: 'custom', config: { mode: 'Source' } }, { id: 'n', provider: 'x', input: [{ lane: 'text', from: 'mine_1' }] }] }, services), ['text']);
		const chat = { components: [{ id: 'chat_1', provider: 'rocketride.chat' }, ...wired] };
		assert.deepEqual(pipeAddressLanes(chat, services, { 'rocketride.chat': { properties: [{ name: 'model' }] } }), ['questions']);
		assert.equal(pipeAddressLanes(chat, services, { 'rocketride.chat': { properties: [{ name: 'mode' }] } }), undefined);
		assert.equal(pipeAddressLanes(chat, services), undefined);
	});

	it('is undefined when several sources and no default leave the address without one', () => {
		assert.equal(pipeAddressLanes({ components: [{ id: 'webhook_1', provider: 'rocketride.webhook' }, { id: 'chat_1', provider: 'rocketride.chat' }] }, services), undefined);
		assert.equal(pipeAddressLanes({ components: [] }, services), undefined);
	});
});

describe('callBodyOf', () => {
	it('sends JSON to a source that accepts only JSON', () => {
		const body = callBodyOf(['json']);
		assert.equal(body.kind, 'json');
		assert.equal(body.contentType, 'application/json');
		assert.equal(body.note, 'This source accepts JSON, so the example sends a JSON body.');
		assert.deepEqual(JSON.parse(body.body), { message: 'Hello from RocketRide' });
	});

	it('sends text to a text source and a question to a chat source', () => {
		assert.equal(callBodyOf(['text']).contentType, 'text/plain; charset=utf-8');
		const question = callBodyOf(['questions']);
		assert.equal(question.kind, 'question');
		assert.equal(question.contentType, 'application/rocketride-question');
		assert.deepEqual(JSON.parse(question.body), { questions: [{ text: 'What is in this document?' }] });
	});

	it('uploads a file to a source that accepts files, the part typed so it reaches its lane', () => {
		const files = callBodyOf(['tags']);
		assert.equal(files.kind, 'file');
		assert.match(files.contentType, /^multipart\/form-data; boundary=/);
		assert.match(files.body, /filename="document\.pdf"\nContent-Type: application\/pdf/);
		assert.equal(files.note, 'This source accepts files, so the example sends a file upload.');
		assert.match(callBodyOf(['image']).body, /Content-Type: image\/png/);
	});

	it('sends the first of several in the stable order and says which', () => {
		const body = callBodyOf(['tags', 'text', 'json', 'audio', 'video', 'image', 'questions']);
		assert.equal(body.kind, 'json');
		assert.equal(body.note, 'This source accepts JSON, text, a question, files, images, audio and video; the example sends a JSON body, the first of them.');
		assert.equal(callBodyOf(['tags', 'text']).kind, 'text');
		assert.equal(callBodyOf(['image', 'tags']).lane, 'tags');
	});

	it('keeps raw bytes for unknown lanes, none declared, or only lanes no body reaches, saying which', () => {
		assert.equal(callBodyOf(undefined).contentType, 'application/octet-stream');
		assert.match(callBodyOf(undefined).note, /not known here/);
		assert.match(callBodyOf([]).note, /declares no input lanes/);
		const other = callBodyOf(['documents', 'table']);
		assert.equal(other.kind, 'binary');
		assert.match(other.note, /\(documents, table\) take no HTTP body type/);
	});
});
