// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// NAME RULE: what the first-use name field takes
// =============================================================================
//
// Letters in any language (accents included), plus spaces, hyphens,
// apostrophes and periods, up to NAME_MAX characters. Never two spaces in a
// row or one at the start. Anything else is taken out as it is typed or
// pasted, and the reason is given so the field can say it for a moment.
// Characters already in the prefilled name always stay, and so does its
// length: the rule is for what the person types.
//
// Written without Unicode property escapes, which some supported browsers
// cannot parse: a character counts as a letter unless it is one of the
// digits (in every script), punctuation or symbols below. Above the first
// plane, only the ideographs of planes 2 and 3 count; the rest there is
// mostly emoji and symbols. Characters are read whole (code points), so a
// letter outside the first plane is never split.

/** The longest name a person can type. */
export const NAME_MAX = 50;

/** The line under the field when Continue is pressed with no name. */
export const NAME_NEEDED = 'Add your name to continue.';

/** Why a typed character or length was refused, as the field says it. */
export const NAME_WHY = {
	chars: 'Letters, spaces, hyphens, apostrophes and periods only.',
	long: 'That is as long as a name can be here.',
} as const;

/** Why something typed was taken out. */
export type NameRefusal = keyof typeof NAME_WHY;

/** The punctuation a name may hold besides letters and spaces. */
const NAME_MARKS = ` '\u2019.-`;

/** Digits, punctuation, symbols, controls and emoji in the first plane: never part of a name. */
// eslint-disable-next-line no-control-regex, no-misleading-character-class -- controls, surrogates and variation selectors are listed on purpose, to be refused
const NOT_LETTER = /[\u0000-\u001f!-,/-@[-`{-\u00bf\u00d7\u00f7\u2000-\u2018\u201a-\u206f\u20a0-\u2bff\u3000-\u303f\ud800-\udfff\ufe00-\ufe0f\ufe30-\ufe4f\uff01-\uff20\uff3b-\uff40\uff5b-\uff65]/;

/** The decimal digits of the other scripts (Arabic-Indic, Devanagari, Thai...): never part of a name. */
const SCRIPT_DIGIT =
	/[\u0660-\u0669\u06f0-\u06f9\u07c0-\u07c9\u0966-\u096f\u09e6-\u09ef\u0a66-\u0a6f\u0ae6-\u0aef\u0b66-\u0b6f\u0be6-\u0bef\u0c66-\u0c6f\u0ce6-\u0cef\u0d66-\u0d6f\u0de6-\u0def\u0e50-\u0e59\u0ed0-\u0ed9\u0f20-\u0f29\u1040-\u1049\u1090-\u1099\u17e0-\u17e9\u1810-\u1819\u1946-\u194f\u19d0-\u19d9\u1a80-\u1a89\u1a90-\u1a99\u1b50-\u1b59\u1bb0-\u1bb9\u1c40-\u1c49\u1c50-\u1c59\ua620-\ua629\ua8d0-\ua8d9\ua900-\ua909\ua9d0-\ua9d9\ua9f0-\ua9f9\uaa50-\uaa59\uabf0-\uabf9]/;

/**
 * Whether one character may be in a name.
 *
 * @param ch - One character (a whole code point).
 * @returns True for a letter, a mark, or the punctuation a name may hold.
 */
function allowed(ch: string): boolean {
	const code = ch.codePointAt(0) ?? 0;
	if (code > 0xffff) return code >= 0x20000 && code <= 0x3ffff;
	return NAME_MARKS.includes(ch) || !(NOT_LETTER.test(ch) || SCRIPT_DIGIT.test(ch));
}

/**
 * Whether the text holds at least one letter: "- . '" alone is not a name.
 *
 * @param text - The field's text.
 * @returns True when a letter is in it.
 */
export function hasLetter(text: string): boolean {
	for (const ch of text) if (!NAME_MARKS.includes(ch) && allowed(ch)) return true;
	return false;
}

/**
 * The name as the field may hold it.
 *
 * @param text - What is in the field now.
 * @param given - The prefilled name.
 * @returns The cleaned text, and why anything was taken out (null when nothing was).
 */
export function cleanName(text: string, given = ''): { value: string; why: NameRefusal | null } {
	let why: NameRefusal | null = null;
	let out = '';
	for (const ch of text) {
		if (!allowed(ch) && !given.includes(ch)) {
			why = why ?? 'chars';
			continue;
		}
		// No leading or double spaces, quietly
		if (ch === ' ' && (out === '' || out.endsWith(' '))) continue;
		out += ch;
	}
	// Counted and cut in whole characters
	const chars = Array.from(out);
	const max = Math.max(NAME_MAX, Array.from(given).length);
	if (chars.length > max) {
		out = chars.slice(0, max).join('');
		why = why ?? 'long';
	}
	return { value: out, why };
}

/**
 * Whether Continue may go on: a name with a letter, or the prefilled name unchanged.
 *
 * @param name - The field's text.
 * @param given - The prefilled name.
 * @returns True when the name is good.
 */
export function nameReady(name: string, given: string): boolean {
	const n = name.trim();
	return hasLetter(n) || (n !== '' && n === given.trim());
}

/**
 * The initials an avatar shows: of the first and the last word.
 *
 * @param name - The name.
 * @returns Up to two capital letters.
 */
export function nameInitials(name: string): string[] {
	const words = name.trim().split(/\s+/).filter(Boolean);
	return (words.length > 1 ? [words[0], words[words.length - 1]] : words).map((w) => Array.from(w)[0].toUpperCase());
}
