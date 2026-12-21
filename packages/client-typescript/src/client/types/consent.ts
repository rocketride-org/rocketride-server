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
 * Consent types: a run's question before an agent from another organization,
 * or a node that is not a platform node, uses a connection, and the owner's
 * answers (`client.consent`).
 */

import type { CredentialScope } from './credentials.js';

/**
 * Why a run asks before it starts, as a `TASK_AUTH_REQUIRED` refusal's
 * `missing` entry says it (never a validation's):
 * - `consent_needed`: the person starting the run may allow the use and has not.
 * - `admin_consent_needed`: only an admin of the connection's level may allow it.
 */
export type ConsentReason = 'consent_needed' | 'admin_consent_needed';

/** What a question is about: one pipeline publication, or one app as a whole. */
export type ConsentSubjectKind = 'pipeline' | 'app';

/** What a person is asked to allow. */
export interface ConsentSubject {
	/** A pipeline publication (or a pipeline the person sent), or an app. */
	kind: ConsentSubjectKind;
	/** The publishing organization: who the publisher is. */
	publisherOrgId: string;
	/** The developer id the name is in. */
	publisher: string;
	/** The publishing organization's display name, null when it is not known; a question and a record carry it, an answer need not send it. */
	publisherName?: string | null;
	/** The registry name (`developerId.pipeId`), the app's id, or a sent pipeline's project id. */
	name: string;
	/** The agent's or the app's display name, null when it is not known; a question and a record carry it, an answer need not send it. */
	title?: string | null;
	/** The version the person meets; null for a pipeline they sent. */
	version: number | null;
}

/** One use as an answer or a request sends it back, and as a record keeps it. */
export interface ConsentUseAnswer {
	/** The connection's type. */
	type: string;
	/** The connection's name, as the node names it. */
	name: string;
	/** The connection's id: the one the name found for the question. */
	connectionId: string;
	/** The node's scoped settings and the values it stores. */
	settings?: Record<string, unknown>;
	/** The node's id. */
	node?: string;
	/** The node's title. */
	title?: string;
	/** The type's display name. */
	label?: string;
	/** The node's provider. */
	provider?: string;
	/** Whether the node is a platform node; one that is not receives the key itself. */
	platformNode?: boolean;
	/** For a node that is not a platform node: the version of its code the node store served; null when it serves no row of it. */
	nodeVersion?: number | null;
	/** For a node that is not a platform node: the content digest of its code; an answer covers that code alone, so another upload asks again. Send it back as the question gave it. */
	nodeSha256?: string;
	/** For an app: the pipeline file the node is in. */
	pipe?: string;
}

/** A request that waits for a level's admins to answer a use (`client.consent.request`). */
export interface ConsentRequested {
	/** When it was last asked (ISO 8601); null when the server does not say. */
	at: string | null;
	/** Whose admins it waits for: the connection's level, `team` or `org`. */
	of: CredentialScope;
}

/** One use a question lists: what the node will use, whose it is, and where the answer stands. */
export interface ConsentUse extends ConsentUseAnswer {
	/** The node's id. */
	node: string;
	/** The node's scoped settings and the values it stores. */
	settings: Record<string, unknown>;
	/** Whether the node is a platform node. */
	platformNode: boolean;
	/** Whose connection the name found. */
	level: CredentialScope;
	/** The person starting the run may allow it (their own, or a level they administer). */
	answerable: boolean;
	/** Its owner allowed it already. */
	granted: boolean;
	/** For a use not allowed that an earlier grant of this agent allowed with other settings: the settings granted then, to show against `settings`. */
	grantedSettings?: Record<string, unknown>;
	/** For a use not allowed that a member of the level already asked its admins for, and whose answer would cover it: that request, so a screen says it waits instead of offering to ask again. */
	requested?: ConsentRequested;
}

/** The question a `TASK_AUTH_REQUIRED` refusal carries (`DAPException.consent`). */
export interface ConsentQuestion {
	/** What is asked about. */
	subject: ConsentSubject;
	/** Every use that needs its owner's consent, granted or not. */
	uses: ConsentUse[];
}

/** How far an answer reaches: this agent, or every agent of its publisher (platform nodes only). */
export type ConsentScope = 'subject' | 'publisher';

/** What `client.consent.answer` sends. */
export interface ConsentAnswerParams {
	/** The subject, as the question gave it. */
	subject: ConsentSubject;
	/** The uses to allow, each as the question listed it. */
	uses: ConsentUseAnswer[];
	/** `subject` (the default) or `publisher`. */
	scope?: ConsentScope;
}

/** What `client.consent.request` sends. */
export interface ConsentRequestParams {
	/** The subject, as the question gave it. */
	subject: ConsentSubject;
	/** The uses an admin is asked to allow. */
	uses: ConsentUseAnswer[];
}

/** One record: an owner's grant, or a member's request waiting for that level's admins. */
export interface ConsentRecord {
	/** The record's id, which `revoke` and `refuse` take. */
	id: string;
	/** `granted` or `waiting`. */
	state: 'granted' | 'waiting';
	/** Whose connections it answers for. */
	owner: { kind: CredentialScope; id: string; name: string };
	/**
	 * What it is for; `kind` `publisher` (and `name` empty) for a trust of every agent of the publisher.
	 * `publisherName` is the publishing organization's display name and `title` the agent's or app's, each null
	 * when it is not known.
	 */
	subject: { kind: ConsentSubjectKind | 'publisher'; publisherOrgId: string; publisher: string; publisherName: string | null; name: string; title: string | null; version: number | null };
	/** The uses it holds. */
	uses: ConsentUseAnswer[];
	/** The member who asked, or null. */
	requestedBy: string | null;
	/** How the member who asked is shown (their display name, else their email), or null. */
	requestedByName?: string | null;
	/** The person who granted it, or null while it waits. */
	answeredBy: string | null;
	/** When it was first written (ISO 8601). */
	createdAt: string | null;
	/** When it last changed (ISO 8601). */
	updatedAt: string | null;
}

/** A use an answer or a request did not take, named, with why. */
export interface ConsentRefused {
	/** The connection's type. */
	type: string;
	/** The connection's name. */
	name: string;
	/** The connection's id. */
	connectionId: string;
	/** Why, in the server's words. */
	text: string;
}

/** What `answer` returns: the grants written (one per owner) and the uses refused. */
export interface ConsentAnswerResult {
	grants: ConsentRecord[];
	refused: ConsentRefused[];
}

/** What `request` returns: the waiting requests written (one per owner) and the uses refused. */
export interface ConsentRequestResult {
	requests: ConsentRecord[];
	refused: ConsentRefused[];
}

/** What `revoke` returns: the grant revoked, and how many live runs that rested on it this server process ended. */
export interface ConsentRevokeResult {
	id: string;
	revoked: boolean;
	/** The runs this server process ended; the other processes end their own. Absent when its runs could not be reached. */
	ended?: number;
}

/** What `list` returns: the grants the person may revoke and the requests they may answer. */
export interface ConsentListing {
	grants: ConsentRecord[];
	requests: ConsentRecord[];
}
