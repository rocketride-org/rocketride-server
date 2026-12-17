// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * Shared helper functions for the flow canvas.
 *
 * Contains lane manipulation and display utilities used across multiple
 * node sub-components.
 */

import { ILaneObject, IService, IServiceCapabilities, IServiceLane } from '../types';
import { hasConfigurableSchema as hasConfigurableProperties } from 'shell';
import { CATEGORY_TITLES } from '../components/panels/create-node/categoryTitles';

// =============================================================================
// Lane Utilities
// =============================================================================

/**
 * Sorts an array of output lanes alphabetically by their type string.
 *
 * Used to render lane handles in a deterministic order on each node.
 * Does not mutate the original array.
 *
 * @param lanes - The unsorted lane array.
 * @returns A new sorted array.
 */
export const sortOutputLanes = (lanes: IServiceLane): IServiceLane => {
	return [...lanes].sort((a, b) => {
		// Normalise: plain strings use themselves as the sort key; objects use .type
		const aValue = typeof a === 'string' ? a : a.type;
		const bValue = typeof b === 'string' ? b : b.type;
		if (aValue < bValue) return -1;
		if (aValue > bValue) return 1;
		return 0;
	});
};

/**
 * Extracts display values for a single output lane entry.
 *
 * Handles both plain string lanes and structured {@link ILaneObject}
 * entries, returning a uniform shape for the lane renderer.
 *
 * @param outputLane - A lane entry from the service definition.
 * @returns An object with type, required flag, source handle ID, and display label.
 */
export const getOutputLaneDisplayValues = (outputLane: string | ILaneObject) => {
	let type = '';
	let required = false;
	let sourceId = '';
	let label = '';

	if (typeof outputLane === 'string') {
		// Simple string lane: derive display label from the lane name
		type = outputLane;
		sourceId = `source-${type}`;
		label = renameLanes(type);
	} else {
		// Structured lane object: extract type and check min connection requirement
		type = outputLane.type;
		required = outputLane.min ? outputLane.min >= 1 : false;
		sourceId = `source-${type}`;
		label = renameLanes(type);
	}

	return { type, required, sourceId, label };
};

/**
 * Maps internal lane identifiers to user-friendly localised labels.
 *
 * @param originalLaneName - The raw lane type string from the service definition.
 * @returns The display label for the lane.
 */
export const renameLanes = (originalLaneName = ''): string => {
	switch (originalLaneName) {
		case 'tags':
			return 'Data';
		default:
			return originalLaneName;
	}
};

/**
 * Maps internal invoke type keys to user-friendly display labels.
 * Add new entries here as new invoke types are introduced.
 */
const INVOKE_TYPE_LABELS: Record<string, string> = {
	llm: 'LLM',
	crewai: 'CrewAI',
	deepagent: 'Deep Agents',
};

/**
 * @param invokeType - The raw invoke type key from the service definition (e.g. "llm", "crewai").
 * @returns The display label for the invoke type.
 */
export const renameInvokeType = (invokeType = ''): string => INVOKE_TYPE_LABELS[invokeType] ?? invokeType.charAt(0).toUpperCase() + invokeType.slice(1);

// =============================================================================
// Form / Inventory Utilities
// =============================================================================

/**
 * True when a service's resolved definition exposes a user-configurable form:
 * at least one leaf that is neither hidden nor a constant. A summary-only
 * catalog entry (no `properties` yet) or a node with nothing to edit renders
 * no config form, so such nodes must never be marked as needing
 * configuration — the user would have nothing to fix.
 *
 * @param service - The catalog entry (summary or full definition).
 * @returns Whether the definition should drive form validation / the red gear.
 */
export const hasConfigurableSchema = (service?: IService): boolean => hasConfigurableProperties(service);

/**
 * Structural equality for config trees (plain JSON data).
 *
 * @param left - One value.
 * @param right - The other value.
 * @returns True when both hold the same data.
 */
export const deepEquals = (left: unknown, right: unknown): boolean => {
	if (left === right) return true;
	if (left === null || right === null || typeof left !== 'object' || typeof right !== 'object') return false;
	if (Array.isArray(left) !== Array.isArray(right)) return false;
	if (Array.isArray(left)) return left.length === (right as unknown[]).length && left.every((item, index) => deepEquals(item, (right as unknown[])[index]));
	const leftKeys = Object.keys(left as object);
	const rightKeys = Object.keys(right as object);
	if (leftKeys.length !== rightKeys.length) return false;
	return leftKeys.every((key) => Object.hasOwn(right as object, key) && deepEquals((left as Record<string, unknown>)[key], (right as Record<string, unknown>)[key]));
};

/**
 * Display-only aliases for inventory category keys. Some `classType` tags are
 * invoke-channel connection contracts rather than standalone node categories, so
 * the Add Node picker should not give them their own section. `deepagent` is the
 * classType a `Deep Agent Subagent` carries so it can be wired into a Deep Agent
 * orchestrator's `deepagent` invoke channel (the picker's invoke matching gates on
 * `classType.includes(channelKey)`), so the tag must stay on the node. Aliasing it
 * onto the `agent` display bucket lists the subagent under AGENT alongside Deep
 * Agent instead of rendering an orphan single-item DEEPAGENT category, without
 * touching the node's real `classType` (so invoke wiring is unaffected).
 */
const CATEGORY_DISPLAY_ALIASES: Record<string, string> = {
	deepagent: 'agent',
};

/** What a person is shown for a node that can be wired to a delivery slot. */
export const DELIVERY_CLASS_DISPLAY = 'Delivery';

/**
 * The names a person is shown for classTypes that say how a node may be
 * WIRED rather than what it is. `onComplete` and `onError` mark a node an
 * Agent source's delivery slots can call; to a person that is one role, so
 * both read as one name. The node keeps its real classTypes, which drive
 * wiring and validation.
 */
const CLASS_DISPLAY_NAMES: Record<string, string> = {
	onComplete: DELIVERY_CLASS_DISPLAY,
	onError: DELIVERY_CLASS_DISPLAY,
};

/**
 * A node's classTypes as a person is shown them: the subtitle on the canvas,
 * the Add Node picker's groups, an agent's interfaces in the catalog.
 *
 * Each class keeps its own position; classes that display alike appear once,
 * where the first of them stood (`tool, onComplete, onError` reads
 * `tool, Delivery`).
 *
 * @param classTypes - The node's classTypes, in its own order.
 * @returns The names to show, in that order, each once.
 */
export const classDisplayNames = (classTypes: readonly string[] | undefined): string[] => {
	const shown: string[] = [];
	for (const classType of classTypes ?? []) {
		const name = Object.hasOwn(CLASS_DISPLAY_NAMES, classType) ? CLASS_DISPLAY_NAMES[classType] : classType;
		if (!shown.includes(name)) shown.push(name);
	}
	return shown;
};

/**
 * A node's subtitle on the canvas: its classTypes as a person is shown them.
 *
 * @param classTypes - The node's classTypes.
 * @returns The names joined with ` · ` (`tool · Delivery`), or undefined when it has none.
 */
export const nodeSubtitle = (classTypes: readonly string[] | undefined): string | undefined => classDisplayNames(classTypes).join(' · ') || undefined;

/**
 * Builds the node inventory from the service catalog. Groups services
 * by their `classType` (e.g., source, llm, database) into categorized buckets,
 * resolves icon paths, applies capability filters (excluding NoSaas services),
 * and marks focused services. The resulting inventory powers the "Add Node" panel
 * on the project canvas.
 *
 * @param forms - The service catalog dictionary.
 * @returns A categorized inventory object keyed by class type, each containing
 *          a dictionary of services with resolved icons and focus flags.
 */
export const buildInventory = (forms: Record<string, IService> = {}) => {
	const _inventory: Record<string, Record<string, IService>> = {
		source: {},
		embedding: {},
		llm: {},
		database: {},
		graph: {},
		filter: {},
		image: {},
		preprocessor: {},
		store: {},
		other: {},
	};

	for (const [key, value] of Object.entries(forms)) {
		// Skip entries that aren't valid pipeline services. The catalog is now
		// summary-only (config sections like Pipe are fetched on demand), so
		// classType presence is the whole gate — a Pipe check would drop
		// every service.
		if (!value.classType?.length) continue;

		// Use bitwise AND to check the NoSaas capability flag; these services
		// are excluded from the SaaS UI and should not appear in the node panel.
		const isNoSaas = value.capabilities && (IServiceCapabilities.NoSaas & value.capabilities) === IServiceCapabilities.NoSaas;

		if (isNoSaas) continue;

		// Check whether this service has the Focus capability (highlighted/promoted in the UI)
		const isFocus = value.capabilities && (IServiceCapabilities.Focus & value.capabilities) === IServiceCapabilities.Focus;

		// A service can belong to multiple class types (e.g., both "llm" and "embedding"),
		// so normalize to an array and register under each category: the names a
		// person is shown, so the delivery slot classes are one "Delivery" group
		const classTypes = classDisplayNames(Array.isArray(value.classType) ? value.classType : [value.classType]);

		for (const classType of classTypes) {
			// Group under the display alias when one exists (e.g. deepagent -> agent),
			// otherwise under the classType itself. Keeps invoke-only classTypes from
			// spawning their own orphan category in the picker.
			const displayType = CATEGORY_DISPLAY_ALIASES[classType] ?? classType;
			const services = displayType in _inventory ? _inventory[displayType] : {};

			// `value.icon` is the raw icon identifier from the service JSON
			// (e.g. "openai.svg"). It is passed straight to the <Icon> component
			// at render time, which resolves it via the build-time icon map.
			const _value = {
				...value,
				focus: isFocus,
			};

			services[key] = _value;
			_inventory[displayType] = services;
		}
	}

	return _inventory;
};

/** One entry of a picker group: the provider key and its service. */
export interface IPickerItem {
	key: string;
	service: IService;
}

/**
 * The Add Node picker's groups from the inventory, filtered by a search.
 *
 * A node listed under another category is not repeated under Tool, so Tool
 * holds the nodes that are nothing else. Delivery does not count as another
 * category: it says how a node may be wired, not what it is, so a delivery
 * node that is a tool stays listed under Tool too. Deprecated services are
 * left out. Source comes first, the rest by display title.
 *
 * @param inventory - From {@link buildInventory}.
 * @param search - The search text; empty lists everything.
 * @returns The non-empty groups by category key, in display order.
 */
export const pickerGroups = (inventory: Record<string, Record<string, IService>> | undefined, search: string): Record<string, IPickerItem[]> => {
	const catalog = inventory ?? {};
	const groups: Record<string, IPickerItem[]> = {};

	// Collect provider keys that appear in categories that say what a node is
	const nonToolKeys = new Set<string>();
	for (const [groupKey, groupServices] of Object.entries(catalog)) {
		if (groupKey === 'tool' || groupKey === DELIVERY_CLASS_DISPLAY) continue;
		for (const providerKey of Object.keys(groupServices)) {
			nonToolKeys.add(providerKey);
		}
	}

	for (const [groupKey, groupServices] of Object.entries(catalog)) {
		const items: IPickerItem[] = [];
		for (const [providerKey, service] of Object.entries(groupServices)) {
			// For the tool category, only include items that don't appear in any other category
			if (groupKey === 'tool' && nonToolKeys.has(providerKey)) continue;

			const title = (service.title ?? '').toLowerCase();
			if (search && !title.includes(search.toLowerCase())) continue;

			const isDeprecated = service.capabilities && (IServiceCapabilities.Deprecated & service.capabilities) === IServiceCapabilities.Deprecated;
			if (isDeprecated) continue;

			items.push({ key: providerKey, service });
		}
		if (items.length > 0) groups[groupKey] = items;
	}

	// Sort keys: "source" first, then alphabetical by display title
	const sortedKeys = Object.keys(groups).sort((a, b) => {
		if (a === 'source') return -1;
		if (b === 'source') return 1;
		const titleA = (CATEGORY_TITLES[a] ?? a).toLowerCase();
		const titleB = (CATEGORY_TITLES[b] ?? b).toLowerCase();
		return titleA.localeCompare(titleB);
	});

	const sorted: Record<string, IPickerItem[]> = {};
	for (const key of sortedKeys) sorted[key] = groups[key];
	return sorted;
};
