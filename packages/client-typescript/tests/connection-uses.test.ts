/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Every answer that describes a version carries what it uses (`uses`), and a
 * publish to an audience what that audience lacks (`unavailable`). A type
 * test: the file compiles only when the types take those shapes.
 */

import { describe, it, expect } from '@jest/globals';
import type { AppManifestEntry, ConnectionUse, DeployArtifact, Deployment, PublicationUses, PublishResult, RocketRideClient, UnavailableReason, UnavailableUse } from '../src/client/index';

/** One recorded use: an app's, so it names its pipeline file. */
const USE: ConnectionUse = {
	node: 'llm_1',
	title: 'Writer',
	provider: 'rocketride.llm_anthropic',
	type: 'anthropic',
	label: 'Anthropic',
	name: 'Anthropic',
	settings: { model: 'claude-haiku-4-5' },
	platformNode: true,
	pipe: 'pipelines/a.pipe',
};

/** The use, as an audience that has no connection of that name lacks it. */
const LACKING: UnavailableUse = { ...USE, reason: 'name_not_found' };

/** What `publishApp()` resolves to. */
type AppPublished = Awaited<ReturnType<RocketRideClient['publishApp']>>;

/** One row of `listDeployments()`. */
type AppRailRow = Awaited<ReturnType<RocketRideClient['listDeployments']>>[number];

describe('what a version uses', () => {
	it('a node that names no connection is recorded with a null name', () => {
		const unnamed: ConnectionUse = { ...USE, name: null, pipe: undefined };
		expect(unnamed.name).toBeNull();
	});

	it('the version rail, the deploy reply and the deployment rows carry uses', () => {
		const artifact: DeployArtifact = { version: 3, uses: [USE] };
		const added: PublishResult = { artifact, unavailable: [LACKING] };
		const deployment: Deployment = { projectId: 'acme.p', version: 3, uses: [USE], unavailable: [] };
		expect([artifact.uses, added.unavailable, deployment.uses, deployment.unavailable]).toEqual([[USE], [LACKING], [USE], []]);
	});

	it('a catalog entry carries uses', () => {
		const entry: AppManifestEntry = { id: 'acme.reports', moduleId: 'acme_reports', name: 'Reports', uses: [USE] };
		expect(entry.uses).toEqual([USE]);
	});

	it('an app publish answers uses and unavailable, and its rail rows carry uses', () => {
		const published: AppPublished = { publish: {}, uses: [USE], unavailable: [LACKING] };
		const row: AppRailRow = { registryVersion: 1, appVersion: '1.0.0', sha256: 's', publishedAt: 1, author: 'a', message: '', state: 'ready', buildStatus: 'ok', buildPhase: '', rungs: [], uses: [USE] };
		expect([published.unavailable, row.uses]).toEqual([[LACKING], [USE]]);
	});

	it('a version that records nothing carries no uses', () => {
		const artifact: DeployArtifact = { version: 1 };
		expect(artifact.uses).toBeUndefined();
	});

	it('each use an audience lacks says why, with the reason the start gives', () => {
		const reasons: UnavailableReason[] = ['no_connection_name', 'name_not_found', 'connection_disabled', 'sign_in_needed'];
		const lacking: UnavailableUse[] = reasons.map((reason) => ({ ...USE, reason }));
		const deployment: Deployment = { uses: [USE], unavailable: lacking };
		const added: PublishResult = { unavailable: lacking };
		const published: AppPublished = { publish: {}, uses: [USE], unavailable: lacking };
		const checked: PublicationUses = { uses: [USE], unavailable: lacking };
		expect([deployment.unavailable, added.unavailable, published.unavailable, checked.unavailable].map((list) => list?.map((use) => use.reason))).toEqual([reasons, reasons, reasons, reasons]);
	});

	it('the check before a publish answers what the publish answers', () => {
		const checked: Awaited<ReturnType<RocketRideClient['deploy']['uses']>> = { uses: [USE], unavailable: [] };
		const nothingRecorded: PublicationUses = {};
		expect([checked.unavailable, nothingRecorded.uses]).toEqual([[], undefined]);
	});
});
