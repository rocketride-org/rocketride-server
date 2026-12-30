import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import type { ChatMessage } from 'shell';
import { BUILD_FAILED, buildingTitle, buildSteps, failureShownBy, firstBuildView, previewCover, STARTER_MARK } from './firstBuild';

test('the starter page still has the line the cover looks for', () => {
	assert.ok(readFileSync('../../packages/client-typescript/src/app-scaffold/index.ts', 'utf8').includes(STARTER_MARK));
});

test('the app shows once its first version is written, built and the turn is over', () => {
	const at = { starter: false, running: false, asking: false, talked: true, watch: 'ok' } as const;
	assert.equal(firstBuildView(at), null);
	assert.equal(firstBuildView({ ...at, running: true }), 'working');
	assert.equal(firstBuildView({ ...at, running: true, asking: true }), 'needs-you');
	assert.equal(firstBuildView({ ...at, watch: 'building' }), 'working');
	assert.equal(firstBuildView({ ...at, watch: 'idle' }), null, 'it never waits for a build that is not running');
	assert.equal(firstBuildView({ ...at, watch: 'idle', ran: true }), 'working', 'run by the person: covered until it is up');
	assert.equal(firstBuildView({ ...at, watch: 'held' }), 'held');
	assert.equal(firstBuildView({ ...at, unbuilt: true }), 'held', 'written, but the starter page is what runs');
	assert.equal(firstBuildView({ ...at, starter: true }), 'stopped');
	assert.equal(firstBuildView({ ...at, starter: true, talked: false, unread: true }), 'unread', 'a refresh does not call a conversation that is loading empty');
	assert.equal(firstBuildView({ ...at, starter: true, talked: false, unread: true, unloaded: true }), 'unloaded');
	assert.equal(firstBuildView({ ...at, starter: true, talked: false }), 'empty');
});

test("the steps are the last turn's, without folders", () => {
	const row = (id: number, sender: string, text: string, sseType?: string) => ({ id, sender, text, sseType }) as ChatMessage;
	const rows = [row(1, 'user', 'a'), row(2, 'status', 'Reading old.ts', 'step'), row(3, 'user', 'b'), row(4, 'status', 'hm', 'thinking'), row(5, 'status', 'Creating app war', 'step'), row(6, 'status', 'Writing apps/war-ui/src/Game.tsx and 2 more', 'step')];
	assert.deepEqual(
		buildSteps(rows, false).map((s) => s.text),
		['Creating app war', 'Writing Game.tsx and 2 more', 'Starting the app']
	);
	assert.deepEqual(
		buildSteps([...rows, row(7, 'status', 'Writing Game.tsx and 2 more', 'step')], true, 'Working out the next step').map((s) => s.text),
		['Creating app war', 'Writing Game.tsx and 2 more', 'Working out the next step'],
		'a repeated step shows once, and the wait after it is the one that spins'
	);
});

test("the preview says the app is building from the moment it opens until a build of it is shown, never leaves the preview shell's not-found screen in view, and names a failed first build", () => {
	// step: the tab opens: no session yet (idle), then the build runs, then the shell has registered the link but not loaded it
	for (const watch of ['idle', 'installing', 'building', 'ok'] as const) {
		assert.equal(previewCover({ signsIn: false, awaitingApproval: false, showsBuild: false, watch }), 'building', watch);
	}
	assert.equal(buildingTitle('Nightstand'), 'Building Nightstand', 'the same words as the first-build cover');
	// step: a build is shown: the app runs, and a later failure is told over it by the bar and the console
	assert.equal(previewCover({ signsIn: false, awaitingApproval: false, showsBuild: true, watch: 'ok' }), null);
	assert.equal(previewCover({ signsIn: false, awaitingApproval: false, showsBuild: true, watch: 'error' }), null);
	// step: the first build failed: the preview says so, with the reason after BUILD_FAILED
	assert.equal(previewCover({ signsIn: false, awaitingApproval: false, showsBuild: false, watch: 'error' }), 'failed');
	assert.equal(BUILD_FAILED, 'The app did not build.');
	// step: the files wait for an approval: the held panel
	assert.equal(previewCover({ signsIn: false, awaitingApproval: true, showsBuild: false, watch: 'held' }), 'held');
	assert.equal(previewCover({ signsIn: false, awaitingApproval: true, showsBuild: false, watch: 'error' }), 'held', 'a refused approval with nothing shown offers Approve and run');
});

test("Builder's stage tells a failed build in one place: a failed first build in the preview's own cover, a build that fails under the running app or under the first-build cover in the bar's banner", () => {
	const at = { signsIn: false, awaitingApproval: false, showsBuild: false, watch: 'error', firstBuildCover: false, bar: true } as const;
	assert.equal(failureShownBy(at), 'preview', 'the first build failed with nothing shown: the cover says it, the bar does not');
	assert.equal(failureShownBy({ ...at, showsBuild: true }), 'bar', 'the app runs: the bar says the later build failed');
	assert.equal(failureShownBy({ ...at, firstBuildCover: true }), 'bar', "the first-build cover is over the preview and gives no reason: the bar's banner does");
	assert.equal(failureShownBy({ ...at, awaitingApproval: true }), 'bar', 'the held panel is up: the refusal is told in the bar');
	assert.equal(failureShownBy({ ...at, watch: 'building' }), null, 'nothing failed');
	// step: in each failed case exactly one of the two places tells it
	for (const showsBuild of [false, true]) {
		for (const firstBuildCover of [false, true]) {
			const by = failureShownBy({ ...at, showsBuild, firstBuildCover });
			const cover = !firstBuildCover && previewCover({ ...at, showsBuild }) === 'failed';
			assert.equal([by === 'bar', cover].filter(Boolean).length, 1, JSON.stringify({ showsBuild, firstBuildCover }));
		}
	}
});

test("a preview that shows its own sign-in (Inherit Auth off, no sign-in of its own yet) is never covered by what the build is doing, so the person can sign in; the held panel still covers it, and a failed build is told in the bar", () => {
	for (const watch of ['idle', 'installing', 'building', 'ok', 'error'] as const) {
		assert.equal(previewCover({ signsIn: true, awaitingApproval: false, showsBuild: false, watch }), null, watch);
	}
	assert.equal(previewCover({ signsIn: true, awaitingApproval: true, showsBuild: false, watch: 'held' }), 'held', 'the files still wait for an approval');
	assert.equal(failureShownBy({ signsIn: true, awaitingApproval: false, showsBuild: false, watch: 'error', firstBuildCover: false, bar: true }), 'bar');
});

test("in Coder, where no bar is drawn, a failed first build under the preview's own sign-in is told in a banner above the preview, beside the sign-in, never over it; what Coder's own toolbar told before stays its own", () => {
	const coder = { signsIn: true, awaitingApproval: false, showsBuild: false, watch: 'error', firstBuildCover: false, bar: false } as const;
	assert.equal(failureShownBy(coder), 'banner', 'the reason is said, and the sign-in stays in reach');
	assert.equal(previewCover(coder), null, 'nothing covers the sign-in');
	assert.equal(failureShownBy({ ...coder, signsIn: false }), 'preview', 'no sign-in in view: the failed cover says it, as before');
	assert.equal(failureShownBy({ ...coder, showsBuild: true }), null, 'a later failure under the running app: the toolbar and the console, as before');
	assert.equal(failureShownBy({ ...coder, awaitingApproval: true }), null, 'the held panel is up, as before');
	assert.equal(failureShownBy({ ...coder, watch: 'building' }), null, 'nothing failed');
});
