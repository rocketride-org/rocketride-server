// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for how a node's classTypes are shown to a person: the
 * delivery slot classes (`onComplete`, `onError`) read as one "Delivery",
 * in the Add Node picker's groups and in the canvas subtitle, while every
 * other class reads as itself. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { IService } from '../types';
import { buildInventory, classDisplayNames, nodeSubtitle, pickerGroups } from './helpers';

/** A catalog entry with only what the picker reads. */
const service = (title: string, classType: string[]): IService => ({ title, classType }) as unknown as IService;

/** Gmail as it now declares itself: a tool the Agent source's delivery slots can call. */
const CATALOG: Record<string, IService> = {
	tool_gmail: service('Gmail', ['tool', 'onComplete', 'onError']),
	alerts: service('Alerts', ['onError']),
	llm_openai: service('OpenAI', ['llm', 'tool']),
	calculator: service('Calculator', ['tool']),
};

/** The non-empty groups of an inventory, each with its provider keys. */
const filled = (inventory: Record<string, Record<string, IService>>): Record<string, string[]> =>
	Object.fromEntries(
		Object.entries(inventory)
			.filter(([, group]) => Object.keys(group).length > 0)
			.map(([key, group]) => [key, Object.keys(group)])
	);

describe('buildInventory', () => {
	it('groups a node with the three classes under tool and Delivery only, once in each', () => {
		const groups = filled(buildInventory({ tool_gmail: CATALOG.tool_gmail }));

		assert.deepEqual(groups, { tool: ['tool_gmail'], Delivery: ['tool_gmail'] });
	});

	it('gathers every delivery-capable node into the one Delivery group, and makes no onComplete or onError group', () => {
		const inventory = buildInventory(CATALOG);

		assert.deepEqual(Object.keys(inventory.Delivery), ['tool_gmail', 'alerts']);
		assert.ok(!('onComplete' in inventory) && !('onError' in inventory));
		// An unrelated node is grouped as it always was
		assert.deepEqual(Object.keys(inventory.llm), ['llm_openai']);
		assert.deepEqual(Object.keys(inventory.tool), ['tool_gmail', 'llm_openai', 'calculator']);
	});
});

describe('pickerGroups', () => {
	it('lists a delivery node that is a tool under Tool and under Delivery, and still keeps an llm out of Tool', () => {
		const groups = pickerGroups(buildInventory(CATALOG), '');

		assert.deepEqual(
			groups.tool.map((item) => item.key),
			['tool_gmail', 'calculator']
		);
		assert.deepEqual(
			groups.Delivery.map((item) => item.key),
			['tool_gmail', 'alerts']
		);
		assert.deepEqual(
			groups.llm.map((item) => item.key),
			['llm_openai']
		);
	});
});

describe('classDisplayNames and nodeSubtitle', () => {
	it('reads the delivery slot classes as one Delivery, where the first of them stood', () => {
		assert.deepEqual(classDisplayNames(['tool', 'onComplete', 'onError']), ['tool', 'Delivery']);
		assert.deepEqual(classDisplayNames(['onComplete', 'tool', 'onError']), ['Delivery', 'tool']);
		assert.equal(nodeSubtitle(['tool', 'onComplete', 'onError']), 'tool · Delivery');
	});

	it('reads a node that declares only onError as Delivery', () => {
		assert.equal(nodeSubtitle(['onError']), 'Delivery');
	});

	it('leaves an unrelated node as it was, and gives no subtitle for no classes', () => {
		assert.equal(nodeSubtitle(['llm', 'tool']), 'llm · tool');
		assert.equal(nodeSubtitle([]), undefined);
		assert.equal(nodeSubtitle(undefined), undefined);
	});
});
