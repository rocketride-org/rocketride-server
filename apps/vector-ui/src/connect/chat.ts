// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Chat: finding a pipeline's chat source, and one question to it. */

import { Question, QuestionType } from 'rocketride';
import type { RocketRideClient } from 'rocketride';
import { interfaceNodes } from 'shared/components/pipe-picker/pipePickerLogic';
import type { IInterfaceNode } from 'shared/components/pipe-picker/pipePickerLogic';

/** The catalog classType of a source that takes questions. */
const CHAT_CLASS_TYPE = 'chat';

/**
 * Reads which source of a pipeline takes questions.
 *
 * @param client - The realm's client.
 * @param address - The pipe's address.
 * @returns The first chat source, with its own address, or null when the pipeline has none.
 */
export async function findChatSource(client: Pick<RocketRideClient, 'interfaces'>, address: string): Promise<IInterfaceNode | null> {
	return interfaceNodes(await client.interfaces(address), CHAT_CLASS_TYPE)[0] ?? null;
}

/**
 * Asks one question, on its own: no earlier question goes with it.
 *
 * @param client - The realm's client.
 * @param address - The chat source's address.
 * @param text - The question.
 * @returns The answers as Markdown, in the pipeline's order; empty when it returned none.
 * @throws What the call threw.
 */
export async function askQuestion(client: Pick<RocketRideClient, 'chat'>, address: string, text: string): Promise<string[]> {
	const question = new Question({ type: QuestionType.PROMPT });
	question.addQuestion(text);
	const result = await client.chat({ token: address, question });

	// The pipeline names its own result fields; `result_types` says which hold answers.
	const lane = (type: string): unknown[] =>
		Object.entries(result.result_types ?? {}).filter(([, t]) => t === type).flatMap(([field]) => result[field] ?? []);
	const answers = lane('answers');
	return (answers.length > 0 ? answers : lane('text'))
		.map((item) => (typeof item === 'string' ? item : `\`\`\`json\n${JSON.stringify(item, null, 2)}\n\`\`\``))
		.filter((item) => item.trim() !== '');
}
