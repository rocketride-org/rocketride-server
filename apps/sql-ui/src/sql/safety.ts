// =============================================================================
// MIT License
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

// =============================================================================
// SQL — PER-CONNECTION SAFETY LEVEL
// =============================================================================
//
// Which statements the editor asks about before running them:
//   strict  — every statement it cannot tell is a read, except transaction
//             control and the session statements SET, USE and RESET. Their
//             server-wide forms (SET GLOBAL, SET PERSIST, SET PASSWORD,
//             RESET MASTER, ...) are asked about.
//   default — the pattern hits of `patternCheck` only.
//   off     — nothing.
//
// The level is stored per connection in the `sql.patternChecks` pref, which
// used to hold a boolean. It only decides what is asked; it never touches the
// execute gate.
// =============================================================================

import { useCallback, useEffect, useRef } from 'react';
import type { MutableRefObject } from 'react';
import type { IPrefsApi } from 'shell';
import type { SqlDialect } from '../connect';
import { classifyStatement, patternCheck } from './classify';
import { stripSqlComments } from './split';

/** How much the editor confirms before a statement runs. */
export type SafetyLevel = 'strict' | 'default' | 'off';

/** Prefs key holding the per-connection safety level (once a boolean). */
const PATTERN_CHECK_PREF = 'sql.patternChecks';

/** Session statements strict lets through although they classify as `other`. */
const SESSION_LEADERS = /^(?:set|use|reset)\b/i;

/** MySQL forms of SET and RESET that change the server or its accounts, not the session. */
const SERVER_WIDE = /^(?:set\b.*\b(?:global|persist|persist_only)\b|set\s+(?:password|default\s+role)\b|reset\s+(?:master|slave|replica|binary|persist|query)\b)/is;

/**
 * Read a stored level. A stored `false` is the old "checks off" and stays off;
 * anything that is not a level, including the old `true`, reads as default.
 *
 * @param stored - The connection's entry in the `sql.patternChecks` pref.
 * @returns The level.
 */
export function readSafetyLevel(stored: unknown): SafetyLevel {
	if (stored === false || stored === 'off') return 'off';
	if (stored === 'strict') return 'strict';
	return 'default';
}

/**
 * A connection's safety level, read from the prefs on every render: every
 * query tab on the connection follows a change made in any of them.
 *
 * @param prefs - The workspace prefs accessor.
 * @param key - The endpoint key.
 * @returns The level, a ref to it for code that outlives a render, and its setter.
 */
export function useSafetyLevel(prefs: IPrefsApi, key: string): { level: SafetyLevel; levelRef: MutableRefObject<SafetyLevel>; setLevel: (level: SafetyLevel) => void } {
	const level = readSafetyLevel((prefs.getPref(PATTERN_CHECK_PREF) as Record<string, unknown> | undefined)?.[key]);
	const levelRef = useRef(level);
	// The accessor of the latest render: a host may hand out one that reads the
	// prefs as they were when it was built, and a running batch keeps its setter.
	const prefsRef = useRef(prefs);
	useEffect(() => {
		levelRef.current = level;
		prefsRef.current = prefs;
	}, [level, prefs]);
	const setLevel = useCallback(
		(next: SafetyLevel): void => {
			const bag = (prefsRef.current.getPref(PATTERN_CHECK_PREF) as Record<string, unknown> | undefined) ?? {};
			// The ref is NOT written here: it follows the stored level only, so a
			// write the prefs drop (no provider, a user switch) cannot leave the
			// run loop on a level the toggle does not show.
			prefsRef.current.setPref(PATTERN_CHECK_PREF, { ...bag, [key]: next });
		},
		[key]
	);
	return { level, levelRef, setLevel };
}

/** What "Run and stop asking" chose for the rest of a batch, and the stored level it was answered at. */
export interface HeldLevel {
	at: SafetyLevel;
	level: SafetyLevel;
}

/**
 * Whether a batch still runs at the level "Run and stop asking" chose. It does
 * until the stored level moves from the one the answer was given at: its own
 * write landing, or another tab setting the level, puts the batch back on the
 * stored one.
 *
 * @param held - The batch's choice, if it made one.
 * @param stored - The connection's stored level now.
 * @returns The choice while it stands, else undefined.
 */
export function stillHeld(held: HeldLevel | undefined, stored: SafetyLevel): HeldLevel | undefined {
	return held && held.at === stored ? held : undefined;
}

/**
 * The confirmation sentence for one statement, or null when the level does not
 * ask about it. A pattern hit is named as one; a write that only strict asks
 * about is not, because no pattern matched it.
 *
 * @param level - The connection's level.
 * @param sql - One statement.
 * @param dialect - The engine dialect.
 * @returns The sentence, or null to run without asking.
 */
export function confirmMessage(level: SafetyLevel, sql: string, dialect: SqlDialect): string | null {
	if (level === 'off') return null;
	const finding = patternCheck(sql, dialect);
	if (finding) return `Pattern check: ${finding.kind} detected. This is a text check, not a database safeguard.`;
	if (level !== 'strict') return null;
	const kind = classifyStatement(sql, dialect);
	if (kind === 'write') return 'Safety level strict: this statement changes data. This is a text check, not a database safeguard.';
	if (kind === 'ddl') return 'Safety level strict: this statement changes the schema. This is a text check, not a database safeguard.';
	if (kind !== 'other' && kind !== 'tx') return null;
	// `other` is anything unrecognised (DO, COPY, CALL, LOAD DATA, ...), so it may write.
	// `tx` includes SET GLOBAL autocommit, so it is checked for server-wide forms too.
	const head = stripSqlComments(sql, dialect).trim();
	if (!head) return null;
	if (!SERVER_WIDE.test(head) && (kind === 'tx' || SESSION_LEADERS.test(head))) return null;
	return 'Safety level strict: this statement is not a known read and may change data. This is a text check, not a database safeguard.';
}
