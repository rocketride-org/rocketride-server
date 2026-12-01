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
 * AddCredentialDialog — the Add credential form (mockup M-3.8): the
 * credential's name, whose it is (yours, your team's, the org's), and its own
 * fields, then Save and the credential's test.
 *
 * The name is held to the keyring's rule (1 to 64 letters, digits, `-` or
 * `_`), said in its hint and checked as it is typed and again on Save, so a
 * name the server would refuse never leaves the form.
 *
 * The fields are the `credentials` block's property definitions, rendered by
 * the node-config form itself, so they get the same widgets, branches and
 * validation as any node field; a `secret` field is a password input. The
 * keyring's test runs on a saved credential (`CredentialsApi.test` takes its
 * id), so Save creates it, the owner's line picks it at once, and the test
 * result shows here with Test again and Done. A type with no test yet is a
 * third outcome, neither pass nor failure: a neutral note and Done. Once
 * saved, the typed values are dropped and nothing of them is shown again.
 *
 * A sign-in (`oauth2`) field cannot finish here yet: its grant returns to the
 * host's OAuth flow, which writes it to a node, and a web sign-in reloads the
 * page. The fields therefore get no OAuth environment (the sign-in button
 * renders disabled, as in any host without one), and a branch holding a
 * sign-in says so and cannot be saved.
 */

import { CSSProperties, ReactElement, useCallback, useMemo, useRef, useState } from 'react';
import type { ServiceProperty } from 'rocketride';
import { Banner, Button, Modal, StatusDot, ToggleGroup, commonStyles } from 'shell';

import NodeConfigForm from '../NodeConfigForm';
import type { INodeConfigFormHandle } from '../NodeConfigForm';
import type { IConfigTree, INodeSchema } from '../model';
import { OAuthEnvProvider } from '../OAuthEnvContext';
import type { IOAuthEnv } from '../OAuthEnvContext';
import PropertyField from '../widgets/PropertyField';
import TextWidget from '../widgets/TextWidget';
import type { CredentialScope, CredentialSummary, CredentialTestResult } from './api';
import { useCredentialsHost } from './CredentialsContext';
import { CREDENTIAL_NAME_HINT, buildCreateInput, credentialNameProblem, credentialTestOutcome, credentialTypeLabel, errorMessage, scopeLabel, signInRequired } from './model';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The owners a new credential may get, in the dropdown's order. */
const SCOPE_OPTIONS: Array<{ id: CredentialScope; label: string }> = [
	{ id: 'user', label: 'Yours' },
	{ id: 'team', label: 'Team' },
	{ id: 'org', label: 'Org' },
];

/** Element ids of the dialog's own fields. */
const NAME_ID = 'rr-credential-name';
const SCOPE_ID = 'rr-credential-scope';

/** No OAuth environment: a sign-in cannot finish in this dialog, so its button renders disabled. */
const NO_OAUTH: IOAuthEnv = { oauth2RootUrl: '', oauthReturnUrl: '' };

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The saved credential's summary line, after Save.
	saved: {
		display: 'flex',
		alignItems: 'baseline',
		gap: 6,
		marginBottom: 12,
		fontSize: 13,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	muted: {
		...commonStyles.textMuted,
	} as CSSProperties,

	// The test's outcome: a status dot and the keyring's words.
	result: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		fontSize: 13,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	// Space above a banner in the body.
	bannerGap: {
		marginTop: 12,
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link AddCredentialDialog}. */
export interface IAddCredentialDialogProps {
	/** The credential type. */
	type: string;
	/** The credential's resolved fields, or null when the engine has not resolved them. */
	fields: ServiceProperty[] | null;
	/** The line is disabled (the panel is saving, the canvas is locked): no new save starts. */
	disabled?: boolean;
	/** Called with the new credential as soon as it is saved (the line picks it). */
	onCreated: (credential: CredentialSummary) => void | Promise<void>;
	/** Closes the dialog. */
	onClose: () => void;
}

/** Where the dialog is: typing, saving, testing the saved credential, or showing the test. */
type Phase = 'editing' | 'saving' | 'testing' | 'tested';

/** Props for {@link CredentialTestView}. */
export interface ICredentialTestViewProps {
	/** The credential type's display word. */
	typeLabel: string;
	/** What the keyring's test returned. */
	result: CredentialTestResult;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders the Add credential dialog.
 *
 * @param props - {@link IAddCredentialDialogProps}.
 * @returns The dialog.
 */
export default function AddCredentialDialog({ type, fields, disabled = false, onCreated, onClose }: IAddCredentialDialogProps): ReactElement {
	const host = useCredentialsHost();
	const formRef = useRef<INodeConfigFormHandle | null>(null);
	const typeLabel = credentialTypeLabel(type);

	// What the person typed; the field values (secrets among them) live only until Save
	const [name, setName] = useState('');
	const [nameTouched, setNameTouched] = useState(false);
	const [scope, setScope] = useState<CredentialScope>('user');
	const [config, setConfig] = useState<IConfigTree>({});

	// Where the dialog is, and what Save and the test returned
	const [phase, setPhase] = useState<Phase>('editing');
	const [saved, setSaved] = useState<CredentialSummary | null>(null);
	const [result, setResult] = useState<CredentialTestResult | null>(null);
	const [error, setError] = useState<string | null>(null);

	// The fields render through the node-config form as a schema of their own
	const schema = useMemo((): INodeSchema => ({ properties: fields ?? [] }), [fields]);
	// The name's problem shows once something is typed (a bad character at once) or Save was pressed (an empty name)
	const nameProblem = nameTouched || name.length > 0 ? credentialNameProblem(name) : null;
	const busy = phase === 'saving' || phase === 'testing';
	// A branch holding a sign-in cannot be saved from here (see the header)
	const needsSignIn = fields ? signInRequired(fields, config) : false;

	/**
	 * Runs the saved credential's test and shows its outcome.
	 *
	 * @param credential - The saved credential.
	 */
	const runTest = useCallback(
		async (credential: CredentialSummary): Promise<void> => {
			if (!host) return;
			setPhase('testing');
			// A test that cannot run is a failed test, in the same words
			try {
				setResult(await host.api.test(credential.id));
			} catch (caught) {
				setResult({ ok: false, message: errorMessage(caught) });
			}
			setPhase('tested');
		},
		[host]
	);

	/**
	 * Saves the credential from the validated field values, hands it to the
	 * line to pick, then tests it.
	 *
	 * @param values - The fields' config tree, validated by the form.
	 */
	const persist = async (values: IConfigTree): Promise<void> => {
		// The name is checked here by the keyring's rule (the form validates only the fields), a
		// sign-in branch is never saved without its grant, and a disabled line starts no save
		if (!host || !fields || disabled || credentialNameProblem(name) !== null || signInRequired(fields, values)) return;
		setPhase('saving');
		setError(null);

		// Step 1: create; a refusal leaves the form as it was so the person can fix it
		let created: CredentialSummary;
		try {
			created = await host.api.create(buildCreateInput({ type, scope, name, properties: fields, config: values }));
		} catch (caught) {
			setError(errorMessage(caught));
			setPhase('editing');
			return;
		}

		// Step 2: the keyring holds the values now; nothing typed stays in the page
		setConfig({});
		setSaved(created);

		// Step 3: the line picks it (it is selected on Save), then the test runs
		await onCreated(created);
		await runTest(created);
	};

	/** Save: the name and the fields validate together; the form calls persist when its fields pass. */
	const handleSave = (): void => {
		setNameTouched(true);
		formRef.current?.submit();
	};

	/** Closing is refused while a save or a test is in flight. */
	const handleClose = (): void => {
		if (!busy) onClose();
	};

	// --- Footer, by phase ------------------------------------------------------
	// A type with no test has nothing to run again: Done alone
	const untestable = result !== null && credentialTestOutcome(result) === 'unavailable';
	const footer =
		phase === 'tested' ? (
			<>
				{!untestable && (
					<Button variant="secondary" small onClick={() => saved && void runTest(saved)}>
						Test again
					</Button>
				)}
				<Button variant="primary" small onClick={onClose}>
					Done
				</Button>
			</>
		) : (
			<>
				<Button variant="ghost" small disabled={busy} onClick={handleClose}>
					Cancel
				</Button>
				<Button variant="primary" small disabled={busy || disabled || !fields || !host || needsSignIn} onClick={handleSave}>
					{phase === 'saving' ? 'Saving…' : phase === 'testing' ? 'Testing…' : 'Save'}
				</Button>
			</>
		);

	return (
		<Modal title={`Add ${typeLabel} credential`} onClose={handleClose} closeOnEscape={!busy} footer={footer}>
			{saved ? (
				// --- After Save: the credential as the keyring holds it, never its values
				<>
					<div style={styles.saved}>
						<span>
							Saved <b>{saved.name}</b>
						</span>
						<span style={styles.muted}>{[saved.origin, scopeLabel(saved)].filter(Boolean).join(' · ')}</span>
					</div>
					{phase === 'testing' && <div style={styles.muted}>Testing the credential…</div>}
					{phase === 'tested' && result && <CredentialTestView typeLabel={typeLabel} result={result} />}
				</>
			) : (
				// --- Before Save: name, owner, and the credential's own fields
				<>
					<PropertyField id={NAME_ID} title="Name" description={CREDENTIAL_NAME_HINT} required error={nameProblem}>
						<TextWidget
							id={NAME_ID}
							type="string"
							stored={name || undefined}
							defaultValue={undefined}
							onChange={(next) => setName(typeof next === 'string' ? next : '')}
							disabled={busy}
							required
							invalid={Boolean(nameProblem)}
							describedBy={nameProblem ? `${NAME_ID}-error ${NAME_ID}-help` : `${NAME_ID}-help`}
							autoFocus
						/>
					</PropertyField>

					<PropertyField id={SCOPE_ID} title="Save to">
						<div role="group" aria-labelledby={`${SCOPE_ID}-label`}>
							<ToggleGroup options={SCOPE_OPTIONS} value={scope} onChange={setScope} disabled={busy} />
						</div>
					</PropertyField>

					{fields ? (
						<OAuthEnvProvider value={NO_OAUTH}>
							<NodeConfigForm ref={formRef} schema={schema} config={config} onChange={setConfig} onSubmit={(values) => void persist(values)} nodeId={`credential-${type}`} disabled={busy} />
						</OAuthEnvProvider>
					) : (
						<Banner variant="warning">The fields of a {typeLabel} credential are not available here yet.</Banner>
					)}

					{needsSignIn && (
						<div style={styles.bannerGap}>
							<Banner variant="warning">A {typeLabel} sign-in cannot be completed in this dialog yet, so this kind of credential cannot be added here.</Banner>
						</div>
					)}

					{error && (
						<div style={styles.bannerGap}>
							<Banner variant="error">{error}</Banner>
						</div>
					)}
				</>
			)}
		</Modal>
	);
}

/**
 * Draws what a saved credential's test came to: a pass with the provider's
 * words, a failure as an error, or, for a type with no test yet, a neutral
 * note that says the credential was saved (not an error: nothing was found
 * wrong with it).
 *
 * @param props - {@link ICredentialTestViewProps}.
 * @returns The outcome.
 */
export function CredentialTestView({ typeLabel, result }: ICredentialTestViewProps): ReactElement {
	switch (credentialTestOutcome(result)) {
		case 'unavailable':
			// No test for the type: the save is what happened, in muted words
			return (
				<div style={styles.muted} role="status">
					{`Saved. Testing is not available for ${typeLabel} yet.`}
				</div>
			);
		case 'passed':
			return (
				<div style={styles.result} role="status">
					<StatusDot variant="success" />
					<span>{result.message || 'The test passed.'}</span>
				</div>
			);
		default:
			// The provider refused it: an error, with its words when it gave some
			return <Banner variant="error">{result.message ? `The test failed: ${result.message}` : 'The test failed.'}</Banner>;
	}
}
