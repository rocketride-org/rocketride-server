// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Sidebar types — shared between VS Code webview and rocket-ui hosts.
 *
 * The host builds a flat array of ProjectEntry (one per .pipe file) and
 * passes it into <SidebarMain>.  The component derives the directory
 * hierarchy on the fly via path parsing (S3-style).
 */



// =============================================================================
// TOOLS/PIPELINES — sidebar data types
// =============================================================================
//
// The Pipelines tool's list/task shapes (moved from modules/sidebar).

// =============================================================================

/** A parsed source component inside a pipeline file. */
export interface ProjectSource {
	/** Component ID (e.g. 'chat_1'). */
	id: string;
	/** Human-readable name (e.g. 'Chat'). */
	name: string;
	/** Provider: the node's full name (e.g. 'rocketride.chat', 'rocketride.webhook'). */
	provider?: string;
}

/**
 * A pipeline file entry — stored in a flat array, hierarchy derived from path.
 *
 * The host is responsible for finding all .pipe files and reading each one
 * to extract projectId and sources before passing them here.
 */
export interface ProjectEntry {
	/** Full relative path (e.g. 'ingest/analyze.pipe' or 'ingest/dir1'). */
	path: string;
	/** Entry type — 'file' (default) or 'dir'. Dirs are only needed when the
	 *  host supports file management (rocket-ui); VS Code omits them. */
	type?: 'file' | 'dir';
	/** Project UUID parsed from the .pipe JSON (files only). */
	projectId?: string;
	/**
	 * The pipeline's display name, the `name` in the .pipe JSON (files only):
	 * every surface shows it, as an app's manifest name is shown, and the
	 * file name only when the pipeline has none.
	 */
	name?: string;
	/** Source components parsed from the .pipe JSON (files only). */
	sources?: ProjectSource[];
	/**
	 * For a BUNDLE entry (a folder shown as one pipeline, plan §9): the `.pipe`
	 * inside it, which is what opening or running the entry acts on; absent on
	 * a flat pipe, whose `path` is the file itself.
	 */
	file?: string;
}

/** Synthesized directory node — returned by getChildren, never stored. */
export interface DirEntry {
	/** Directory name (e.g. 'ingest'). */
	name: string;
	/** Full directory path (e.g. 'ingest/dir1'). */
	path: string;
	/** Always 'dir'. */
	type: 'dir';
}

/**
 * One live run of an entry, kept when the server names the run: by its
 * control id, by its full address, or both. An entry can hold several (the
 * Builder's Play and an app's run of the same pipeline are two controls at
 * one address), and they are what lets the entry outlive the end of one of
 * them and follow its runs when their file appears in the workspace or
 * leaves it (taskFold's reconcileTasks): the key alone does not say which
 * run a `projectId.sourceId` entry is.
 */
export interface TaskRunIdentity {
	projectId: string;
	sourceId: string;
	/** The run's full address, `developerId.projectId.sourceId`, when the server sent it. */
	address?: string;
	/** The run's control id, when the server sent it (see {@link TaskRunRef}). */
	controlId?: string;
	/** The task's display name, when the server sent one. */
	name?: string;
}

/**
 * Runtime state of one sidebar entry: a local pipeline's source under
 * 'projectId.sourceId', any other run under its full address (taskFold's
 * taskKeyOf).
 */
export interface ActiveTaskState {
	/** True while any run of the entry is live. */
	running: boolean;
	errors: string[];
	warnings: string[];
	/** The entry's live runs, those the server names (see {@link TaskRunIdentity}); absent on an ended entry and for runs the server does not name. */
	runs?: TaskRunIdentity[];
}

/**
 * What names ONE run for an action on it (Stop, Open): its control id, the
 * handle every task command takes, and its full address. Project and source
 * alone name the CALLER's run of that project and source, which is another
 * run when the row is some other address's (taskFold's controlIdOfRun).
 */
export interface TaskRunRef {
	/** The run's control id, as its lifecycle events and snapshot rows carry it. */
	controlId?: string;
	/** The run's full address, when the server sent it. */
	address?: string;
}

/** An unknown task running on the server with no local .pipe file. */
export interface UnknownTask extends TaskRunRef {
	projectId: string;
	sourceId: string;
	displayName: string;
	projectLabel: string;
	/** The run's full address (`developerId.projectId.sourceId`), when the server sent it: what it is matched by. */
	address?: string;
}

