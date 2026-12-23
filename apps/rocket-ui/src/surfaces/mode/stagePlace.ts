// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What Builder's stage shows: one conversation, and one document beside it (an app, a pipeline, any other
 * open document). Read from Documents' own state; a mode switch writes nothing. The one thing kept is which
 * document belongs to a conversation, on the conversation's editor (`viewState.beside`), so each session comes
 * back with its app.
 *
 * Only type imports, so the tests run it over plain state.
 */

import type { Documents, DocumentsState } from 'shell';

/** The view-state key: the document beside a conversation; null once the person closed it. */
const BESIDE = 'beside';

/** The view-state key: every document the conversation has had beside it, oldest first. */
const VIEWS = 'views';

/** One editor on the stage. */
export interface StageEditor {
	readonly id: string;
	readonly uri: string;
	readonly groupId: string;
	/** Its index in the group, for setActiveEditor. */
	readonly index: number;
}

/** What the stage shows; neither when nothing is open. */
export interface StagePick {
	readonly chat?: StageEditor;
	readonly beside?: StageEditor;
}

type StageDocs = Pick<Documents, 'getState' | 'updateEditorViewState' | 'setActiveEditor' | 'requestCloseEditor'>;

const isChat = (uri: string): boolean => uri.startsWith('tool:agent/');

/** Is this document drawn by the App Builder, which brings its own bar? The New App wizard is not. */
export const isAppDocument = (uri: string): boolean => uri.startsWith('tool:apps/') && uri !== 'tool:apps/newapp';

/**
 * Does the open document `docUri` show the target `uri`? An app also matches its by-folder tab
 * (`tool:apps/<id>/<folder>`); the wizard matches only itself, never the by-folder tab of an app named `newapp`.
 */
export function showsTarget(uri: string, docUri: string): boolean {
	return docUri === uri || (isAppDocument(uri) && docUri.startsWith(`${uri}/`));
}

/** An app is one view, whether it was opened by its id or by its folder. */
const sameView = (a: string, b: string): boolean => showsTarget(a, b) || showsTarget(b, a);

/** The document kept beside a conversation: undefined when it never had one, null when it was closed. */
function besideOf(state: DocumentsState, editorId: string): string | null | undefined {
	return state.editors[editorId]?.viewState?.[BESIDE] as string | null | undefined;
}

/** Every editor where it sits; `shown` when its group shows it. */
const placed = (state: DocumentsState): Array<StageEditor & { shown: boolean }> => Object.values(state.groups).flatMap((group) => group.editorIds.map((id, index) => ({ id, uri: state.editors[id]?.documentUri ?? '', groupId: group.id, index, shown: group.activeEditorIndex === index })));

/**
 * Which editors the stage shows.
 * - The active document is always on it. When that is not a conversation, the conversation stays the last one
 *   shown; with none (a page reload), it is one that keeps the document, else one its group shows.
 * - Beside a conversation: the document it keeps, while open. One that never had any takes an app that
 *   another group shows, as Coder had them side by side, unless another conversation keeps that app. Only a
 *   conversation that came from Coder does so: a session started on the stage starts with nothing beside it.
 *
 * @param state - Documents' state.
 * @param lastChat - The editor id of the conversation shown last.
 * @param fromCoder - The editors that were open when the stage came on; all of them when not given.
 */
export function stageOf(state: DocumentsState, lastChat?: string, fromCoder?: ReadonlySet<string>): StagePick {
	const all = placed(state);
	const chats = all.filter((e) => isChat(e.uri)).sort((a, b) => Number(b.id === lastChat) - Number(a.id === lastChat));
	const active = all.find((e) => e.groupId === state.activeGroupId && e.shown);

	if (active && !isChat(active.uri)) {
		const chat = chats.find((e) => e.id === lastChat) ?? chats.find((e) => besideOf(state, e.id) === active.uri) ?? chats.find((e) => e.shown);
		return { ...(chat ? { chat } : {}), beside: active };
	}

	const chat = active ?? chats.find((e) => e.id === lastChat) ?? chats.find((e) => e.shown);
	if (!chat) return {};
	const kept = besideOf(state, chat.id);
	const beside = kept ? all.find((e) => e.uri === kept) : kept === undefined && (!fromCoder || fromCoder.has(chat.id)) ? all.find((e) => e.shown && e.groupId !== chat.groupId && isAppDocument(e.uri) && !chats.some((other) => other.uri !== chat.uri && besideOf(state, other.id) === e.uri)) : undefined;
	return { chat, ...(beside ? { beside } : {}) };
}

/** The session of the conversation that keeps this app beside it (the one on the stage first), however the app was opened (by id or by folder). */
export function sessionBeside(state: DocumentsState, appId: string): string | undefined {
	const keeps = (id: string): boolean => {
		const beside = besideOf(state, id);
		return !!beside && showsTarget(`tool:apps/${appId}`, beside);
	};
	const chats = Object.values(state.editors).filter((e) => isChat(e.documentUri) && keeps(e.id));
	const onStage = stageOf(state, stageChat()).chat?.id;
	return (chats.find((e) => e.id === onStage) ?? chats[0])?.documentUri.split('/')[1];
}

/** Keeps `uri` beside a conversation (null: closed). Writes only a change. */
export function keepBeside(docs: Pick<StageDocs, 'getState' | 'updateEditorViewState'>, chatEditorId: string, uri: string | null): void {
	const state = docs.getState();
	if (!state.editors[chatEditorId] || besideOf(state, chatEditorId) === uri) return;
	const open = Object.values(state.editors).map((e) => e.documentUri);
	const had = viewsOf(state, chatEditorId).filter((v) => open.some((o) => sameView(o, v)));
	const views = uri === null || had.some((v) => sameView(v, uri)) ? had.map((v) => (uri !== null && sameView(v, uri) ? uri : v)) : [...had, uri];
	docs.updateEditorViewState(chatEditorId, { ...state.editors[chatEditorId].viewState, [BESIDE]: uri, [VIEWS]: views });
}

const viewsOf = (state: DocumentsState, editorId: string): string[] => (state.editors[editorId]?.viewState?.[VIEWS] as string[] | undefined) ?? [];

/** The documents a conversation has had beside it that are still open, to go back to. One also open in a Coder pane is its editor on the stage. */
export function stageViews(state: DocumentsState, chatEditorId: string, besideId?: string): StageEditor[] {
	const open = placed(state);
	return viewsOf(state, chatEditorId).flatMap((uri) => open.find((e) => e.id === besideId && sameView(e.uri, uri)) ?? open.find((e) => e.uri === uri) ?? open.find((e) => sameView(e.uri, uri)) ?? []);
}

/**
 * Closes a document of the stage, asking first when it has unsaved edits. The conversation's next one takes its
 * place; after the last, the conversation has the stage.
 *
 * @param editorId - The document's editor; the one beside the conversation when not given.
 */
export async function closeBeside(docs: StageDocs, editorId?: string): Promise<void> {
	const state = docs.getState();
	const { chat, beside } = stageOf(state, shownChat);
	const id = editorId ?? beside?.id;
	if (!id) return;
	const uri = state.editors[id]?.documentUri ?? '';
	if (id !== beside?.id) {
		if ((await docs.requestCloseEditor(id)) && chat) dropView(docs, chat.id, uri);
		return;
	}
	const next =
		chat &&
		stageViews(state, chat.id, id)
			.filter((view) => view.id !== id)
			.pop();
	const after = next ?? chat;
	// before the close: the closed editor's group would bring its own next one onto the stage
	if (after) docs.setActiveEditor(after.groupId, after.index);
	const closed = await docs.requestCloseEditor(id);
	if (!closed) return docs.setActiveEditor(beside.groupId, beside.index);
	if (!chat) return;
	// unless another view came beside it while the save prompt was up
	const now = besideOf(docs.getState(), chat.id);
	if (!next && (!now || sameView(now, uri))) keepBeside(docs, chat.id, null);
	dropView(docs, chat.id, uri);
}

/** Takes a closed document from the conversation's views: it may still be open in a Coder pane. */
function dropView(docs: StageDocs, chatEditorId: string, uri: string): void {
	const state = docs.getState();
	const views = viewsOf(state, chatEditorId);
	const left = views.filter((v) => !sameView(v, uri));
	if (left.length < views.length) docs.updateEditorViewState(chatEditorId, { ...state.editors[chatEditorId]?.viewState, [VIEWS]: left });
}

// The stage on screen, for callers outside React (the agent's show_view, the start screen).
let stageOn = false;
let shownChat: string | undefined;

/** Records what is on screen; the stage alone calls it. */
export function setStage(on: boolean, chat: string | undefined): void {
	stageOn = on;
	shownChat = chat;
}

/** The editor of the conversation on the stage. */
export const stageChat = (): string | undefined => (stageOn ? shownChat : undefined);

/** Whether Builder's stage is on screen now. */
export const isStageOn = (): boolean => stageOn;

// The document beside the conversation, over the whole stage.
let expanded = false;
const expandedListeners = new Set<() => void>();

export const isStageExpanded = (): boolean => expanded;

export function setStageExpanded(next: boolean): void {
	if (next === expanded) return;
	expanded = next;
	for (const listener of [...expandedListeners]) listener();
}

export function subscribeStageExpanded(listener: () => void): () => void {
	expandedListeners.add(listener);
	return () => void expandedListeners.delete(listener);
}
