// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A status that takes a moment to build: the last one published is the status
 * as it was when last asked for, whatever order the builds finish in.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { LatestPublish } from '../shared/util/latestPublish';

interface IStatus {
	rejected: boolean;
}

/** Builds that the test finishes by hand, in any order. */
function handBuilt(): { build: () => Promise<IStatus>; finish: Array<(status: IStatus) => void> } {
	const finish: Array<(status: IStatus) => void> = [];
	return {
		finish,
		build: () =>
			new Promise<IStatus>((resolve) => {
				finish.push(resolve);
			}),
	};
}

/** Lets the builds that were finished publish. */
const settle = async (): Promise<void> => {
	for (let turn = 0; turn < 4; turn += 1) await Promise.resolve();
};

test('a refusal still being built does not outlive the connection that followed it', async () => {
	const { build, finish } = handBuilt();
	const published: IStatus[] = [];
	const feed = new LatestPublish<IStatus>(build, (status) => String(status.rejected), (status) => published.push(status));

	// Nothing refused was published
	feed.refresh();
	finish[0]({ rejected: false });
	await settle();
	assert.deepEqual(published, [{ rejected: false }]);

	// A connection is refused: its status is being built
	feed.refreshIfChanged('true');
	assert.equal(finish.length, 2);
	// The connection succeeds before that build ends. What was last published says "not refused" too
	feed.refreshIfChanged('false');
	assert.equal(finish.length, 3);

	// The refusal's build ends last of all
	finish[2]({ rejected: false });
	finish[1]({ rejected: true });
	await settle();

	assert.deepEqual(published[published.length - 1], { rejected: false });
	assert.equal(published.filter((status) => status.rejected).length, 0);
});

test('a build that a later one has overtaken publishes nothing', async () => {
	const { build, finish } = handBuilt();
	const published: IStatus[] = [];
	const feed = new LatestPublish<IStatus>(build, (status) => String(status.rejected), (status) => published.push(status));

	feed.refresh();
	feed.refresh();
	finish[0]({ rejected: true });
	await settle();
	assert.deepEqual(published, []);

	finish[1]({ rejected: false });
	await settle();
	assert.deepEqual(published, [{ rejected: false }]);
});

test('an unchanged status with no build on its way builds nothing', async () => {
	const { build, finish } = handBuilt();
	const published: IStatus[] = [];
	const feed = new LatestPublish<IStatus>(build, (status) => String(status.rejected), (status) => published.push(status));

	// Before anything was published, every key is a change
	feed.refreshIfChanged('false');
	assert.equal(finish.length, 1);
	finish[0]({ rejected: false });
	await settle();

	feed.refreshIfChanged('false');
	assert.equal(finish.length, 1);

	feed.refreshIfChanged('true');
	assert.equal(finish.length, 2);
	finish[1]({ rejected: true });
	await settle();
	assert.deepEqual(published, [{ rejected: false }, { rejected: true }]);
});
