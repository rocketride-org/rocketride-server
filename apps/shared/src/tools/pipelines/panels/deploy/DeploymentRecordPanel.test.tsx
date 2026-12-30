// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the deployment drawer's Stop, mounted: the control id
 * is taken when Stop is pressed and a refresh while the confirmation is open
 * does not change it; the confirmation closes when confirmed, so a refusal is
 * read in the footer and pressing again never resends the same id; and a live
 * source whose run Stop may not act on (another member's call) shows why
 * instead of Stop. The record view is not drawn (DetailPanel draws its footer
 * only). Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React from 'react';

import { installFakeDom } from '../../fakeDom.testkit';

const load = createRequire(__filename);

// step: the stand-ins record what the drawer hands the shell's controls; set on the stub module itself,
// which the panel's named imports read at render time
type Pressable = { label: string; onClick: () => void };
const seen: { buttons: Pressable[]; dialog: { onConfirm: () => void; onCancel: () => void } | null } = { buttons: [], dialog: null };
const textOf = (n: React.ReactNode): string => (n == null || typeof n === 'boolean' ? '' : typeof n === 'string' || typeof n === 'number' ? String(n) : Array.isArray(n) ? n.map(textOf).join('') : React.isValidElement(n) ? textOf((n.props as { children?: React.ReactNode }).children) : '');
const shellStub = load('shell') as Record<string, unknown>;
shellStub.Button = (p: { children?: React.ReactNode; onClick: () => void }) => {
	seen.buttons.push({ label: textOf(p.children), onClick: p.onClick });
	return null;
};
shellStub.ConfirmDialog = (p: { onConfirm: () => void; onCancel: () => void }) => {
	seen.dialog = p;
	return null;
};
// step: each render of the drawer starts with the panel, drawn before the confirmation, so what one
// render hands the controls replaces what the one before handed them (a closed dialog leaves none)
shellStub.DetailPanel = (p: { footer?: React.ReactNode }) => {
	seen.buttons = [];
	seen.dialog = null;
	return React.createElement('div', null, p.footer);
};

// step: the panel loads only after the stand-ins above are in place; a static import would load it first
const { DeploymentRecordPanel } = load('./DeploymentRecordPanel') as typeof import('./DeploymentRecordPanel');
const { fetchDeployment } = load('../../deploy/deployOps') as typeof import('../../deploy/deployOps');
const { drawerStopProps } = load('../../deploy/drawerState') as typeof import('../../deploy/drawerState');

/** The organization row's record of source 'web', live; Stop acts on the run with id `shown`, if any. */
function record(shown: string | undefined, onStopSource: (id: string) => Promise<void>, stopNote?: string): never {
	return {
		teamName: 'Org',
		sourceId: 'web',
		sourceName: 'Web',
		canControl: true,
		deployment: { pipelineName: 'docs', state: 'enabled' },
		runningSources: { web: true },
		runningControls: shown ? { web: shown } : {},
		...(stopNote ? { stopNote } : {}),
		onStopSource,
	} as never;
}

/** Mounts the drawer in the stand-in document. */
async function mount(): Promise<{ render: (data: never) => Promise<void>; text: () => string; done: () => Promise<void> }> {
	const dom = installFakeDom();
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	const container = dom.document.body.appendChild(dom.document.createElement('div'));
	const root = createRoot(container as unknown as HTMLElement);
	return {
		render: async (data) => {
			seen.buttons = [];
			seen.dialog = null;
			await React.act(async () => root.render(<DeploymentRecordPanel open onClose={() => {}} fallbackTitle="x" data={data} />));
		},
		text: () => container.textContent,
		done: async () => {
			await React.act(async () => root.unmount());
			dom.uninstall();
		},
	};
}

const stop = (): Pressable | undefined => seen.buttons.find((b) => b.label === 'Stop');

test('the id is taken when Stop is pressed; a refresh to a successor while the dialog is open does not change it', async () => {
	const stopped: string[] = [];
	const onStop = async (id: string) => void stopped.push(id);
	const m = await mount();
	try {
		await m.render(record('c-shown', onStop));
		await React.act(async () => stop()?.onClick());
		assert.ok(seen.dialog, 'the confirmation is open');
		await m.render(record('c-successor', onStop));
		await React.act(async () => seen.dialog?.onConfirm());
		assert.deepEqual(stopped, ['c-shown']);
	} finally {
		await m.done();
	}
});

test('a refused Stop closes the confirmation and its sentence is read in the footer; pressing again takes the new id', async () => {
	const sent: string[] = [];
	const onStop = async (id: string) => {
		sent.push(id);
		if (id === 'c-shown') throw new Error('That run has already ended, or you may no longer stop it; nothing was stopped.');
	};
	const m = await mount();
	try {
		await m.render(record('c-shown', onStop));
		await React.act(async () => stop()?.onClick());
		await React.act(async () => seen.dialog?.onConfirm());
		assert.equal(seen.dialog, null, 'the confirmation closed');
		assert.match(m.text(), /nothing was stopped/);
		// the drawer refreshed: a run that started since is the one Stop now takes
		await m.render(record('c-next', onStop));
		await React.act(async () => stop()?.onClick());
		await React.act(async () => seen.dialog?.onConfirm());
		assert.deepEqual(sent, ['c-shown', 'c-next']);
	} finally {
		await m.done();
	}
});

test("a live source whose run is another member's call offers no Stop and says why", async () => {
	const m = await mount();
	try {
		await m.render(record(undefined, async () => {}, "No Stop: the run is another member's call, or it has just ended. Stop here ends only your own run or the scheduled one."));
		assert.equal(stop(), undefined);
		assert.match(m.text(), /another member's call/);
	} finally {
		await m.done();
	}
});

test("the note of another member's call reaches the drawer from the server's answer", async () => {
	// The organization row's source web is live, and the lookup finds no run of yours and none unattended
	const connection = shellStub.ConnectionManager as { getInstance: () => unknown };
	const original = connection.getInstance;
	const client = {
		deploy: {
			get: async () => ({ teamId: '=org/o1', rung: 'org', state: 'enabled', schedules: {} }),
			artifact: async () => ({ components: [] }),
			history: async () => ({ rows: [] }),
			versions: async () => ({ rows: [] }),
			preview: async () => ({ valid: false }),
		},
		call: async () => ({ tasks: [{ source: 'web', audience: '=org/o1', runKind: 'deploy', pipeline: { project_id: 'docs' } }] }),
		getTaskToken: async () => {
			throw Object.assign(new Error('Your pipeline is not running'), { code: 'TASK_NOT_REGISTERED' });
		},
	};
	connection.getInstance = () => ({ getClient: () => client, isConnected: () => true, getAccountInfo: () => undefined, getCachedServices: () => null });
	const m = await mount();
	try {
		const loaded = await fetchDeployment('docs', '=org/o1', 'web');
		await m.render({ ...(record(undefined, async () => {}) as object), ...drawerStopProps(loaded, async () => {}) } as never);
		assert.equal(stop(), undefined);
		assert.match(m.text(), /another member's call/);
	} finally {
		connection.getInstance = original;
		await m.done();
	}
});
