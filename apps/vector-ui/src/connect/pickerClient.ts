// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { interfaceNodes } from 'shared/components/pipe-picker/pipePickerLogic';
import type { IPipePickerClient } from 'shared/components/pipe-picker';

/** The catalog classType the picker lists: the store nodes. */
export const STORE_CLASS_TYPE = 'store';

/** The catalog classType of the nodes that answer tool calls. */
const TOOL_CLASS_TYPE = 'tool';

/**
 * The client the picker reads through. The app only makes tool calls, and
 * some stores answer none (a file store, Elasticsearch), so a store node is
 * kept only when the pipe lists it as a tool too. That is the node's kind: a
 * node whose tools are switched off is still listed, and refuses on open.
 *
 * @param client - The realm's client.
 * @returns A client whose `interfaces()` lists only stores that are also tools.
 */
export function pickerClient(client: IPipePickerClient): IPipePickerClient {
	return {
		call: (command, args, options) => client.call(command, args, options),
		async interfaces(address) {
			const answer = await client.interfaces(address);
			const interfaces = Object.fromEntries(
				Object.entries(answer?.interfaces ?? {}).map(([at, byClass]) => {
					const tools = new Set(byClass?.[TOOL_CLASS_TYPE]?.map((node) => node.nodeId));
					return [at, { ...byClass, [STORE_CLASS_TYPE]: (byClass?.[STORE_CLASS_TYPE] ?? []).filter((node) => tools.has(node.nodeId)) }];
				}),
			);
			return { ...answer, interfaces };
		},
	};
}

/**
 * The name of a node, when it is a store that answers tool calls. The node is
 * found by its id alone: the pipe lists a store under its own address, while
 * the caller may hold the address of one of its runs.
 *
 * @param client - The realm's client.
 * @param address - An address of the pipe.
 * @param nodeId - The node's component id.
 * @returns The name, or null when the pipe has no such store.
 */
export async function storeNodeName(client: IPipePickerClient, address: string, nodeId: string): Promise<string | null> {
	const stores = interfaceNodes(await pickerClient(client).interfaces(address), STORE_CLASS_TYPE);
	return stores.find((node) => node.nodeId === nodeId)?.name ?? null;
}
