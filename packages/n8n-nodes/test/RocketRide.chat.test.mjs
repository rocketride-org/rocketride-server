import { describe, it, expect } from 'vitest';
import { buildChatBody } from '../nodes/RocketRide/helpers.ts';

describe('buildChatBody', () => {
	it('wraps a question in the RocketRide question envelope', () => {
		const { body, contentType } = buildChatBody({ question: 'What is this doc about?' });
		expect(contentType).toBe('application/rocketride-question');
		const q = JSON.parse(body);
		expect(q.type).toBe('question');
		expect(q.questions).toEqual([{ text: 'What is this doc about?' }]);
		expect(q.expectJson).toBe(false);
		expect(q.role).toBeUndefined();
	});

	it('sets expectJson and role when provided', () => {
		const q = JSON.parse(buildChatBody({ question: 'extract emails', expectJson: true, role: 'analyst' }).body);
		expect(q.expectJson).toBe(true);
		expect(q.role).toBe('analyst');
	});
});
