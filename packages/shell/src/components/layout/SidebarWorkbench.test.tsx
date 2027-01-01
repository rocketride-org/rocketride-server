// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The rail over whatever the workspace file holds as the module list: a value that is not a list of ids must not stop the shell drawing.

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';

import { findAll, shallow } from '../../util/testShallow';

const load = createRequire(__filename);

/** Loads a module and stands in some of its members for every module that loads it later. */
function standIn(path: string, members: Record<string, unknown>): void {
	const real = load(path) as Record<string, unknown>;
	load.cache[load.resolve(path)]!.exports = { ...real, ...members };
}

let storedPins: unknown;
const prefs = { snapshot: () => ({ devToolPins: storedPins }), get: (key: string) => (key === 'devToolPins' ? storedPins : undefined), set: () => undefined, subscribe: () => () => undefined, ready: Promise.resolve() };
const VIEWS = [{ id: 'explorer', title: 'Files' }, { id: 'agent', title: 'Agent' }];
standIn('../workspace/WorkspaceContext', { useWorkspace: () => ({ activeAppId: 'rocketride.pipeBuilder', loadedApps: {} }) });
standIn('../workspace/prefsStore', { realmPrefsHub: () => ({ partition: () => prefs }) });
standIn('./HostChromeContext', { useHostChromeState: () => ({ sidebarContent: null, sidebarViews: VIEWS }) });
standIn('./useSidebarFooterMenu', { useSidebarFooterMenu: () => ({ footerMenuItems: [], homeAppId: 'rocketride.hello' }) });
const SidebarWorkbench = (load('./SidebarWorkbench') as typeof import('./SidebarWorkbench')).default;

/** The rail's buttons, each as its title and whether it can be dragged. */
function rail(pins: unknown): Array<[string, boolean]> {
	storedPins = pins;
	const tree = shallow(SidebarWorkbench as never, { variant: 'vscode', themeConfig: {}, account: {} } as never).render();
	return findAll(tree, (el) => el.props.role === 'tab').map((el) => [el.props.title, el.props.draggable]);
}

test('a stored module list makes the views it names draggable', () => {
	assert.deepEqual(rail(['builtin.agent']), [['Files', false], ['Agent', true]]);
});

test('a stored value that is not a list of ids still draws the rail, with nothing to drag', () => {
	for (const pins of ['x', { a: 1 }, 7, true, 0, null, [5, null]]) {
		assert.deepEqual(rail(pins), [['Files', false], ['Agent', false]], JSON.stringify(pins));
	}
});
