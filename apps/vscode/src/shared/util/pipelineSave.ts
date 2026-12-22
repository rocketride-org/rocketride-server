// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * pipelineSave — the save flow for pipeline documents in the grid editor.
 *
 * Saved (titled) documents save in place through VS Code. UNTITLED documents
 * run the native OS Save dialog ourselves, because VS Code's built-in untitled
 * Save As can neither default into a subfolder nor force the `.pipe` extension
 * (and we deliberately do not register a `.pipe` language). Driving the dialog
 * lets us default into the configured pipelines directory — created first so it
 * can never fall back to the process CWD — with a `.pipe` filter.
 *
 * One implementation for both save surfaces (the Ctrl+S keybinding scoped to
 * the grid editor and the webview Save button via `project:requestSave`) so the
 * two can never diverge.
 */

import * as vscode from 'vscode';
import * as path from 'path';
import { ConfigManager } from '../../config';
import { starterReadme, withStoreBlock } from './pipeFileDecision';

// =============================================================================
// SETTINGS
// =============================================================================

/**
 * Resolves `rocketride.defaultPipelinePath` to a workspace-relative,
 * '/'-separated directory (e.g. "pipelines").
 *
 * The setting's default carries a `${workspaceFolder}/` prefix, stripped here
 * because callers root the value at the workspace folder. An empty string means
 * "the workspace root itself".
 *
 * The setting is CONTRACTUALLY workspace-relative, so values that could escape
 * the workspace — absolute paths, Windows drive-qualified paths, or `..`
 * segments — fall back to the documented default instead of letting
 * {@link savePipelineDocument} create directories outside the workspace.
 */
export function resolveDefaultPipelineDir(): string {
	// Fall back to the documented default when the setting is unset/empty.
	const raw = ConfigManager.getInstance().getConfig()?.defaultPipelinePath || 'pipelines';
	// step: normalize to a '/'-separated path with the documented prefix gone.
	const normalized = raw
		.replace(/^\$\{workspaceFolder\}[/\\]?/, '')
		.replace(/\\/g, '/')
		.replace(/\/+$/, '');
	// step: reject workspace escapes (absolute / drive-qualified / '..'),
	// dropping empty and '.' segments so "./pipelines//" still resolves.
	const segments = normalized.split('/').filter((s) => s !== '' && s !== '.');
	const escapesWorkspace = /^([a-zA-Z]:|\/)/.test(normalized) || segments.includes('..');
	return escapesWorkspace ? 'pipelines' : segments.join('/');
}

// =============================================================================
// SAVE FLOW
// =============================================================================

/**
 * Saves a pipeline document.
 *
 * Titled documents save in place (`document.save()`). Untitled documents open
 * the native Save dialog defaulted into the configured pipelines directory with
 * a `.pipe` filter; on confirm the content is written, the untitled buffer is
 * reverted-and-closed (its content is on disk, so no discard prompt), and the
 * saved `.pipe` re-opens in the grid editor. A cancelled dialog leaves the
 * dirty untitled document open.
 *
 * @param document - The pipeline document backing the active grid editor.
 * @returns The URI the document was saved to, or undefined when nothing was
 *          saved (dialog cancelled, no workspace, or the in-place save failed)
 *          — callers gating work on "saved first" (e.g. run) key off this.
 */
export async function savePipelineDocument(document: vscode.TextDocument): Promise<vscode.Uri | undefined> {
	// step: titled files are plain native in-place saves.
	if (!document.isUntitled) {
		const saved = await document.save();
		return saved ? document.uri : undefined;
	}

	const folder = vscode.workspace.workspaceFolders?.[0];
	if (!folder) {
		vscode.window.showErrorMessage('Cannot save pipeline: no workspace folder open');
		return undefined;
	}

	// step: ensure the configured pipelines directory exists so the Save dialog
	// can default INTO it (a missing dir is what made the OS dialog fall back to
	// the CWD during the demo).
	const dir = resolveDefaultPipelineDir();
	const dirUri = dir ? vscode.Uri.joinPath(folder.uri, ...dir.split('/')) : folder.uri;
	await vscode.workspace.fs.createDirectory(dirUri);

	// step: native OS Save dialog — the untitled name suggested inside the
	// pipelines directory, .pipe filter so the OS appends the extension.
	const base = document.uri.path.split('/').pop() || 'Untitled-1';
	const suggestedName = base.toLowerCase().endsWith('.pipe') ? base : `${base}.pipe`;
	const target = await vscode.window.showSaveDialog({
		defaultUri: vscode.Uri.joinPath(dirUri, suggestedName),
		filters: { 'RocketRide Pipeline': ['pipe'] },
		saveLabel: 'Save Pipeline',
	});
	if (!target) {
		// User cancelled — keep the dirty untitled document open.
		return undefined;
	}

	// step: the pipe lands at the typed path (plan §9: no folder rule; the OS
	// dialog ran its own overwrite confirm). The name is the FILE's; the
	// pipeline's id lives inside the file and is not derived from it. Write
	// the content as it is (the id inside it stands), drop the untitled buffer
	// without a discard prompt (its content is on disk now), then reopen the
	// saved file in the grid editor via the *.pipe custom-editor association.
	// A save stamps the default store block when the pipe has none (plan §9),
	// as the will-save hook does for titled files.
	const text = document.getText();
	const stamped = withStoreBlock(text) ?? text;
	await vscode.workspace.fs.writeFile(target, Buffer.from(stamped, 'utf8'));
	if (stamped !== text) {
		try {
			await ensureStarterReadme(target, stamped);
		} catch (error) {
			vscode.window.showWarningMessage(`The pipeline is saved, but its starter README could not be written (${error instanceof Error ? error.message : String(error)}).`);
		}
	}
	await vscode.commands.executeCommand('workbench.action.revertAndCloseActiveEditor');
	await vscode.commands.executeCommand('vscode.openWith', target, 'rocketride.page.project');
	return target;
}

/**
 * Writes the starter README beside a pipe that was just given the default
 * store block, when the folder has no such file: the block names
 * `./README.md`, and the file it names exists from the start. A README that
 * is already there is never replaced: two pipes may share a folder and its
 * README.
 *
 * @param uri - The pipe file.
 * @param text - The pipe's text as written (with the default block).
 * @returns The README written, or undefined when none was needed.
 * @throws When the README could not be written.
 */
export async function ensureStarterReadme(uri: vscode.Uri, text: string): Promise<vscode.Uri | undefined> {
	const readme = starterReadme(text, path.basename(uri.fsPath).replace(/\.pipe$/i, ''));
	if (!readme) return undefined;
	const target = vscode.Uri.joinPath(uri, '..', ...readme.relPath.split('/'));
	try {
		await vscode.workspace.fs.stat(target);
		return undefined;
	} catch {
		// Not there: written below
	}
	await vscode.workspace.fs.writeFile(target, Buffer.from(readme.content, 'utf8'));
	return target;
}
