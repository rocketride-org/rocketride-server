// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * node:test suite for a sign-in connection's sign-in: what it asks the
 * provider for, the grant the broker's return becomes, the accesses that grant
 * covers, the channel a host hands a return over on, and the control's states.
 * The broker is stood in by the query parameters it returns with: no provider
 * is reached. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { mock, test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { Button } from '../button/Button';
import { find, shallow } from '../../util/testShallow';
import { OAuthEnvProvider } from './OAuthEnvContext';
import type { ISignInResult } from './signIn';
import { brokerRefusesReturn, coveredAccesses, deliverSignInReturn, grantFromReturn, isReturnFor, onSignInReturn, requestedScopes, returnFromUrl, returnOrigin, signInResult, signInState } from './signIn';
import SignInControl, { signInUrl } from './widgets/SignInControl';
import type { ISignInControlProps } from './widgets/SignInControl';

const ROOT = 'https://oauth2.rocketride.ai';
const G = 'https://www.googleapis.com/auth';

/** A sign-in's state as `signInState` makes one: 64 hex digits. */
const STATE = '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef';

/** Google's broker return: its tokens as JSON in `tokens`, its state beside them. */
function googleReturn(tokens: Record<string, unknown>): Record<string, string> {
	return { tokens: JSON.stringify(tokens), state: JSON.stringify({ type: 'user' }) };
}

test('a sign-in asks for the scopes of every access the connection allows, all levels for "*"', () => {
	assert.deepEqual(requestedScopes('google', { driveAccess: ['readonly'], sheetsAccess: ['write'] }), [`${G}/drive.readonly`, `${G}/spreadsheets`]);
	assert.deepEqual(requestedScopes('google', { docsAccess: '*' }), [`${G}/documents.readonly`, `${G}/documents`]);
	assert.deepEqual(requestedScopes('microsoft', { outlookMailAccess: ['send'] }), ['Mail.Read', 'Mail.Send']);
	// A setting or level the type does not offer asks for nothing
	assert.deepEqual(requestedScopes('google', { model: ['gpt'], driveAccess: ['admin'] }), []);
});

test('the sign-in URL names the provider, the scopes and where the broker returns', () => {
	const url = new URL(signInUrl(ROOT, 'google', [`${G}/drive.readonly`, `${G}/spreadsheets`], 'https://app.example/pipelines', STATE));
	assert.equal(url.origin + url.pathname, `${ROOT}/google`);
	assert.equal(url.searchParams.get('scope'), `${G}/drive.readonly ${G}/spreadsheets`);
	assert.equal(url.searchParams.get('baseURL'), 'https://app.example/pipelines');
	assert.equal(url.searchParams.get('type'), 'user');
});

test('the sign-in URL carries the sign-in state, as the node id the broker echoes in its own state', () => {
	const url = new URL(signInUrl(ROOT, 'google', [`${G}/drive.readonly`], 'https://app.example/pipelines', STATE));
	assert.equal(url.searchParams.get('node_id'), STATE);
});

test('a sign-in state is 32 random bytes, new for each sign-in', () => {
	const first = signInState();
	assert.match(first, /^[0-9a-f]{64}$/);
	assert.notEqual(signInState(), first);
});

test('only a return whose broker state echoes the sign-in state is that sign-in’s', () => {
	const tokens = '{"access_token":"a"}';
	assert.equal(isReturnFor({ tokens, state: JSON.stringify({ node_id: STATE, type: 'user' }) }, STATE), true);
	// A crafted return: no state, another sign-in's, the bare value, a state that is no JSON
	assert.equal(isReturnFor({ tokens }, STATE), false);
	assert.equal(isReturnFor({ tokens, state: JSON.stringify({ node_id: STATE.replace('0', '1') }) }, STATE), false);
	assert.equal(isReturnFor({ tokens, state: STATE }, STATE), false);
	assert.equal(isReturnFor({ tokens, state: '{bad' }, STATE), false);
	// No sign-in waiting has no state, and no return matches it
	assert.equal(isReturnFor({ tokens, state: JSON.stringify({ node_id: '' }) }, ''), false);
});

test('the sign-in control returns the grant and the accesses it covers to its caller', () => {
	const params = googleReturn({ access_token: 'at', refresh_token: 'rt', expiry_date: 4102444800000, scope: `${G}/drive.readonly ${G}/spreadsheets`, hd: 'example.com' });
	const asked = { driveAccess: ['readonly', 'write'], sheetsAccess: ['readonly', 'write'] };
	const result = signInResult(params, 'google', asked, ROOT, requestedScopes('google', asked));
	const grant = JSON.parse(result.grant) as Record<string, unknown>;
	assert.deepEqual(grant, { access_token: 'at', refresh_token: 'rt', scope: `${G}/drive.readonly ${G}/spreadsheets`, token_type: 'Bearer', expiry_date: 4102444800000, hd: 'example.com', oauth_server_url: `${ROOT}/refresh` });
	// Drive write was asked for and not granted; Sheets write covers Sheets read
	assert.deepEqual(result.allowed, { driveAccess: ['readonly'], sheetsAccess: ['readonly', 'write'] });
});

test('a grant covers by the providers own implications', () => {
	assert.deepEqual(coveredAccesses('google', { gmailAccess: '*' }, 'https://mail.google.com/', []), { gmailAccess: ['readonly', 'modify', 'send', 'settings', 'settings_sharing', 'full'] });
	assert.deepEqual(coveredAccesses('google', { gmailAccess: ['readonly', 'send'] }, `${G}/gmail.modify`, []), { gmailAccess: ['readonly'] });
	// Microsoft names scopes under Graph's resource URL, in any case; ReadWrite covers Read
	assert.deepEqual(coveredAccesses('microsoft', { wordAccess: '*', onedriveAccess: ['write'] }, 'https://graph.microsoft.com/files.readwrite openid', []), { wordAccess: ['readonly', 'write'], onedriveAccess: ['write'] });
	// A grant naming no scope is taken to cover what was asked
	assert.deepEqual(coveredAccesses('microsoft', { excelAccess: ['write'] }, undefined, requestedScopes('microsoft', { excelAccess: ['write'] })), { excelAccess: ['write'] });
});

test('a grant naming no scope covers only what the sign-in asked for, of what the connection allows now', () => {
	const asked = requestedScopes('microsoft', { wordAccess: ['readonly'], outlookCalendarAccess: ['readonly'] });
	// Word write was allowed while the sign-in waited, and the calendar taken away: neither is covered
	assert.deepEqual(coveredAccesses('microsoft', { wordAccess: ['readonly', 'write'] }, undefined, asked), { wordAccess: ['readonly'] });
	assert.deepEqual(coveredAccesses('microsoft', { wordAccess: ['readonly', 'write'] }, '', asked), { wordAccess: ['readonly'] });
	const params = googleReturn({ access_token: 'at', refresh_token: 'rt' });
	assert.deepEqual(signInResult(params, 'microsoft', { wordAccess: ['readonly', 'write'] }, ROOT, asked).allowed, { wordAccess: ['readonly'] });
});

test('a broker error, or a return with no token, is refused with a sentence', () => {
	assert.throws(() => grantFromReturn({ oauth_error: 'access_denied' }, ROOT), /did not complete: access_denied/);
	assert.throws(() => grantFromReturn({ tokens: '{"scope": "x"}' }, ROOT), /no token/);
	assert.throws(() => grantFromReturn({ tokens: '{bad' }, ROOT), /could not be read/);
	// Microsoft's broker may return the refresh token alone: the server refreshes it on first use
	assert.deepEqual(JSON.parse(grantFromReturn({ refresh_token: 'rt' }, ROOT)), { refresh_token: 'rt', oauth_server_url: `${ROOT}/refresh` });
});

test('the return is read from the sign-in window when it comes back to the app', () => {
	assert.equal(returnFromUrl('https://accounts.google.com/o/oauth2/auth?scope=x'), null);
	assert.deepEqual(returnFromUrl('https://app.example/pipelines?tokens=%7B%7D&state=s'), { tokens: '{}', state: 's' });
	assert.equal(returnFromUrl('not a url'), null);
});

test('a host hands a return to the sign-in waiting for it, and to nothing once it stops waiting', () => {
	const received: Record<string, string>[] = [];
	const stop = onSignInReturn((params) => received.push({ ...params }));
	assert.equal(deliverSignInReturn({ tokens: '{"access_token":"a"}', state: '' }), true);
	stop();
	assert.equal(deliverSignInReturn({ tokens: '{"access_token":"b"}', state: '' }), false);
	assert.deepEqual(received, [{ tokens: '{"access_token":"a"}', state: '' }]);
	// Something that is no return is never delivered
	assert.equal(deliverSignInReturn({ state: 'only' }), false);
});

test('the control offers the sign-in, or the signed-in state with sign in again', () => {
	const env = { oauth2RootUrl: ROOT, oauthReturnUrl: '' };
	const render = (signedIn: boolean) =>
		renderToStaticMarkup(
			<OAuthEnvProvider value={env}>
				<SignInControl type="microsoft" allowed={{ excelAccess: ['write'] }} signedIn={signedIn} onSignedIn={() => undefined} />
			</OAuthEnvProvider>
		);
	assert.match(render(false), /Sign in with Microsoft/);
	const signedIn = render(true);
	assert.match(signedIn, /Signed in/);
	assert.match(signedIn, /Sign in again/);
});

test('an access taken away while the sign-in waits stays away: the result covers what the connection allows when the return comes', () => {
	// The host's environment, as its provider would give it: the system browser opens the sign-in
	const context = (OAuthEnvProvider as unknown as { _context: { _currentValue: unknown } })._context;
	const was = context._currentValue;
	const opened: string[] = [];
	context._currentValue = { oauth2RootUrl: ROOT, oauthReturnUrl: '', onOpenExternal: (url: string) => opened.push(url) };
	try {
		const results: ISignInResult[] = [];
		const control = shallow(SignInControl, { type: 'google', allowed: { driveAccess: ['readonly', 'write'] }, signedIn: false, onSignedIn: (result: ISignInResult) => results.push(result) } as ISignInControlProps);
		(find(control.render(), (element) => element.type === Button)!.props as { onClick: () => void }).onClick();
		const state = new URL(opened[0]).searchParams.get('node_id') ?? '';
		// Write is taken away while the browser is open, and the grant comes back with both
		control.render({ allowed: { driveAccess: ['readonly'] } });
		deliverSignInReturn({ tokens: JSON.stringify({ access_token: 'at', scope: `${G}/drive.readonly ${G}/drive` }), state: JSON.stringify({ node_id: state }) });
		assert.deepEqual(results.map((result) => result.allowed), [{ driveAccess: ['readonly'] }]);
	} finally {
		context._currentValue = was;
	}
});

// =============================================================================
// A SIGN-IN THAT DOES NOT COME BACK
// =============================================================================

test('the hosted broker refuses a local return address, known from the two addresses alone', () => {
	for (const local of ['http://localhost:5565/', 'http://127.0.0.1:5565/x', 'http://127.4.5.6/', 'http://[::1]:5565/', 'http://app.localhost/']) assert.equal(brokerRefusesReturn(ROOT, local), true, local);
	// A hosted address, another broker (a developer's own), or no address at all: nothing is known
	assert.equal(brokerRefusesReturn(ROOT, 'https://cloud.rocketride.ai/pipelines'), false);
	assert.equal(brokerRefusesReturn('http://localhost:8080', 'http://localhost:5565/'), false);
	assert.equal(brokerRefusesReturn(ROOT, ''), false);
	assert.equal(returnOrigin('http://localhost:5565/settings?x=1'), 'http://localhost:5565');
});

/**
 * Draws the control on the web with a sign-in window stood in, its timers mocked.
 *
 * @param page - The page's own address, which the sign-in returns to.
 * @returns The control, its window, and a tick of the timers.
 */
function onTheWeb(page: string) {
	const url = new URL(page);
	const popup = { closed: false, location: { href: 'about:blank' }, close: () => undefined };
	const was = (globalThis as { window?: unknown }).window;
	(globalThis as { window?: unknown }).window = { location: { origin: url.origin, pathname: url.pathname }, open: () => popup };
	const context = (OAuthEnvProvider as unknown as { _context: { _currentValue: unknown } })._context;
	const env = context._currentValue;
	context._currentValue = { oauth2RootUrl: ROOT, oauthReturnUrl: '' };
	mock.timers.enable({ apis: ['setInterval', 'setTimeout'] });
	const control = shallow(SignInControl, { type: 'google', allowed: { driveAccess: ['readonly'] }, signedIn: false, onSignedIn: () => undefined } as ISignInControlProps);
	const restore = () => {
		mock.timers.reset();
		context._currentValue = env;
		(globalThis as { window?: unknown }).window = was;
	};
	return { control, popup, restore, click: () => (find(control.render(), (element) => element.type === Button)!.props as { onClick: () => void }).onClick() };
}

/** Every string a tree draws, in order. */
function textOf(node: React.ReactNode): string[] {
	if (typeof node === 'string') return [node];
	if (Array.isArray(node)) return node.flatMap(textOf);
	if (React.isValidElement(node)) return textOf((node.props as { children?: React.ReactNode }).children);
	return [];
}

test('from a local address on the hosted broker, a line beside the button says the sign-in will be refused; the button stays', () => {
	const { control, restore } = onTheWeb('http://localhost:5565/settings');
	try {
		const tree = control.render();
		assert.ok(textOf(tree).includes('The sign-in service does not accept a local address (http://localhost:5565): signing in from here shows invalid_redirect_url.'));
		assert.equal((find(tree, (element) => element.type === Button)!.props as { disabled?: boolean }).disabled, false);
	} finally {
		restore();
	}
	// A hosted address says nothing beside the button
	const hosted = onTheWeb('https://cloud.rocketride.ai/settings');
	try {
		assert.equal(textOf(hosted.control.render()).some((text) => text.includes('invalid_redirect_url')), false);
	} finally {
		hosted.restore();
	}
});

test('a sign-in window closed with no return says so in words, naming the address the broker may have refused; Cancel says nothing', () => {
	const { control, popup, restore, click } = onTheWeb('https://cloud.rocketride.ai/settings');
	try {
		click();
		assert.ok(textOf(control.render()).join('').includes('Waiting for Google…'));
		// The person closes the window that showed the broker's JSON
		popup.closed = true;
		mock.timers.tick(500);
		const tree = control.render();
		assert.ok(textOf(tree).includes("The sign-in window closed without signing in. If it showed invalid_redirect_url, the sign-in service does not accept this server's address (https://cloud.rocketride.ai)."));
		assert.equal(textOf(tree).join('').includes('Waiting for Google…'), false);
	} finally {
		restore();
	}
	// Cancel ends the wait the person chose to end: no sentence
	const cancelled = onTheWeb('https://cloud.rocketride.ai/settings');
	try {
		cancelled.click();
		(find(cancelled.control.render(), (element) => element.type === Button)!.props as { onClick: () => void }).onClick();
		cancelled.popup.closed = true;
		mock.timers.tick(500);
		assert.equal(textOf(cancelled.control.render()).some((text) => text.includes('sign-in window closed')), false);
	} finally {
		cancelled.restore();
	}
});

test('a sign-in that waits too long ends, saying why it may not have come back', () => {
	const { control, restore, click } = onTheWeb('http://127.0.0.1:5565/');
	try {
		click();
		mock.timers.tick(10 * 60 * 1000);
		assert.ok(textOf(control.render()).includes("The sign-in took too long and was stopped. If its window showed invalid_redirect_url, the sign-in service does not accept this server's address (http://127.0.0.1:5565)."));
	} finally {
		restore();
	}
});

