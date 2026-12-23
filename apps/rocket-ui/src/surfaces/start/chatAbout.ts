// =============================================================================
// CHAT ABOUT — a new conversation beside an app that has none on the stage
// =============================================================================

import { AgentSession } from 'shared/modules/agent/agent';
import { getDocs } from '../../docs';
import { findEditor } from '../../agent/userView';
import { keepBeside, stageChat, stageOf } from '../mode/stagePlace';

/** What a new conversation's start box opens with, by session id, until the box holds it as its draft. */
export const openings = new Map<string, string>();

/** Starts a conversation beside the app on the stage. Its box names the app, so the first message is about it. */
export function chatAbout(appName: string): void {
	const docs = getDocs();
	const beside = docs && stageOf(docs.getState(), stageChat()).beside;
	if (!docs || !beside) return;
	const session = AgentSession.newSession();
	openings.set(session.sessionId, `In ${appName}, `);
	const uri = `tool:agent/${session.sessionId}`;
	docs.openStaticDocument(uri, session.title);
	const chat = findEditor(docs.getState(), (u) => u === uri);
	if (chat) keepBeside(docs, chat.editorId, beside.uri);
}
