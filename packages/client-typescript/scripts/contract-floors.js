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

'use strict';

// =============================================================================
// contract-floors — floor keys, per-major scoping, frozen-bundle reading and
// released-floor immutability
// =============================================================================
//
// The pure half of freeze-client-api.js: everything that decides WHICH floors
// hold the live surface, how a frozen floor's body is read back, how each type
// pin of the conformance file is named and asserted, and whether a released
// floor changed against a base revision (git only). It needs no TypeScript
// toolchain, so its tests run with `node --test` alone:
//
//     node --test packages/client-typescript/scripts/contract-floors.test.js
//
// Floors are scoped per MAJOR (decided 2026-11-11; named-pipes plan section 13,
// Step 7, "Contract floors across a major"). The SDK is semver, so a 2.x
// surface is held against the 2.x floors only. The 1.x floors stay in
// contract/versions/ as immutable history and are never checked against a 2.x
// surface; a major bump is the one place the surface may narrow.
// =============================================================================

const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

// =============================================================================
// FROZEN BUNDLE MARKERS
// =============================================================================

// Markers wrapping the generated declaration body inside each version file, so
// the no-op comparison can isolate the bundle from the provenance header.
const BEGIN = '// ===== BEGIN FROZEN BUNDLE — do not edit =====';
const END = '// ===== END FROZEN BUNDLE =====';

// Where a breaking change is decided. Printed by every floor failure.
const DECISION_NOTE =
	'Breaking changes require a MAJOR/MINOR decision: floors hold within a major, and the surface may ' +
	'narrow only with a major bump (named-pipes plan section 13, Step 7, "Contract floors across a major").';

// =============================================================================
// FLOOR KEYS
// =============================================================================

/**
 * The floor key for a package version: its MAJOR.MINOR.
 *
 * @param {string} version - A package.json version such as '2.0.0'.
 * @returns {string|null} The key ('2.0'), or null when the version does not parse.
 */
function keyFromVersion(version) {
	const m = /^(\d+)\.(\d+)\.\d+/.exec(String(version));
	return m ? `${m[1]}.${m[2]}` : null;
}

/**
 * The MAJOR of a floor key.
 *
 * @param {string} key - A floor key such as '1.6'.
 * @returns {number} The major (1).
 */
function majorOf(key) {
	return Number(key.split('.')[0]);
}

/**
 * Numeric (major, minor) comparator for floor keys.
 *
 * @param {string} a - Key like '1.3'.
 * @param {string} b - Key like '1.10'.
 * @returns {number} Standard comparator result.
 */
function compareKeys(a, b) {
	const [am, an] = a.split('.').map(Number);
	const [bm, bn] = b.split('.').map(Number);
	return am - bm || an - bn;
}

/**
 * Enumerate the frozen floor keys present in a versions directory, sorted
 * ascending by (major, minor) so "earliest version that froze a type" is well
 * defined. Every major is listed: scoping is the caller's job.
 *
 * @param {string} versionsDir - The contract/versions directory.
 * @returns {string[]} Sorted keys, e.g. ['1.3', '1.5', '2.0'].
 */
function listFrozenKeys(versionsDir) {
	if (!fs.existsSync(versionsDir)) return [];
	return fs
		.readdirSync(versionsDir)
		.map((f) => /^v(\d+\.\d+)\.d\.ts$/.exec(f))
		.filter(Boolean)
		.map((m) => m[1])
		.sort(compareKeys);
}

/**
 * The floors that hold a surface of the given key: those of the SAME major,
 * ascending. A floor of another major is history and is never enforced.
 *
 * @param {string[]} keys - Every frozen floor key.
 * @param {string} key - The current package floor key.
 * @returns {string[]} The same-major keys, ascending.
 */
function floorsOfMajor(keys, key) {
	const major = majorOf(key);
	return keys.filter((k) => majorOf(k) === major).sort(compareKeys);
}

/**
 * The floors newer than the package's own key. A package version moved
 * behind an existing floor would make a released floor read as the
 * in-progress one (re-mintable, skipped by the released-floor check), so every
 * mode of the freeze script refuses to run while this is non-empty.
 *
 * @param {string} key - The current package floor key.
 * @param {Iterable<string>} keys - Floor keys from any source (duplicates allowed).
 * @returns {string[]} The distinct newer keys, ascending.
 */
function floorsNewerThan(key, keys) {
	return [...new Set(keys)].filter((k) => compareKeys(k, key) > 0).sort(compareKeys);
}

/**
 * Identifier-safe form of a floor key ('1.3' -> '1_3') for generated names.
 *
 * @param {string} key - The floor key.
 * @returns {string} The identifier fragment.
 */
function idFor(key) {
	return key.replace('.', '_');
}

// =============================================================================
// FROZEN BUNDLE READING
// =============================================================================

/**
 * Normalize line endings to LF. A Windows checkout with core.autocrlf=true
 * writes CRLF into the working tree, while the generator always emits LF;
 * comparing the two raw would report drift on an unchanged surface.
 *
 * @param {string} text - Text with any line endings.
 * @returns {string} The text with LF line endings only.
 */
function normalizeEol(text) {
	return text.replace(/\r\n?/g, '\n');
}

/**
 * Extract the declaration body between the BEGIN/END markers of a version
 * file, with LF line endings, trimmed.
 *
 * @param {string} fileContent - The version file's text.
 * @returns {string|null} The body, or null when a marker is missing or END precedes BEGIN.
 */
function extractBundleBody(fileContent) {
	const text = normalizeEol(fileContent);
	// Step 1: BEGIN, then the first END after it (an END before BEGIN is no bundle)
	const start = text.indexOf(BEGIN);
	if (start === -1) return null;
	const bodyStart = start + BEGIN.length;
	const end = text.indexOf(END, bodyStart);
	if (end === -1) return null;
	return text.slice(bodyStart, end).trim();
}

// =============================================================================
// CONFORMANCE PINS
// =============================================================================
//
// The per-TYPE half of the generated conformance file. Each frozen exported
// type is pinned once per floor of the major that declares it; a pin is an
// import of the frozen type, the live type, and two assertions.

/**
 * Give every type pin a unique identifier fragment (the part after `Frozen_`,
 * `_t_` and `_k_`). The earliest declaring floor keeps the bare type name, a
 * later one adds its key (`Foo__v2_1`). Type names are unique, but a later
 * pin's fragment can equal another type's bare name (a type literally named
 * `Foo__v2_1`): such a fragment is numbered (`Foo__v2_1_2`) until it is
 * unique, so no two pins share an import alias or an assertion name. Bare
 * names are reserved first, so a collision never renames an existing pin.
 *
 * @param {Map<string, {key: string, arity: number}[]>} pins - type -> its declaring floors, ascending.
 * @returns {Map<string, string[]>} type -> one fragment per pin, in pin order.
 */
function assignPinAliases(pins) {
	// Step 1: every earliest pin keeps its type's bare name
	const used = new Set(pins.keys());
	const aliases = new Map();
	// Step 2: a later pin adds its floor key, numbered while that is taken
	for (const [name, list] of pins) {
		aliases.set(
			name,
			list.map(({ key }, i) => {
				if (i === 0) return name;
				const base = `${name}__v${idFor(key)}`;
				let alias = base;
				for (let n = 2; used.has(alias); n += 1) alias = `${base}_${n}`;
				used.add(alias);
				return alias;
			})
		);
	}
	return aliases;
}

/**
 * The helper types the type pins use, declared once per checker file.
 *
 *  - `_AllKeys<T>`: the keys of every branch of a union (`keyof` of a union is
 *    only the keys all its branches share).
 *  - `_NeverKeys<T>`: the properties of `T` whose type is `never` (a required
 *    member both sides declare with incompatible types; an optional one keeps
 *    `undefined`, so it never counts).
 *  - `_Overlap<C, F>`: the live branches whose intersection with `F` is
 *    satisfiable: not `never` (a conflicting discriminant reduces it to
 *    `never`) and with no `never` property (TypeScript keeps an object whose
 *    `value: string & number` is `never`, so that is checked here).
 *  - `_Served<C, F>`: the live branches that serve the frozen branch `F`: those
 *    assignable to it, else those that overlap it. A broad discriminant
 *    (`kind: 'a' | 'b'`) serves the `'a'` branch without being assignable to it.
 *  - `_DroppedKeys<F, C>`: per frozen branch the live type still serves, the
 *    keys no serving live branch declares — recursively checking method and
 *    constructor parameter objects and nested object members up to a bounded
 *    depth so dropping an optional property from an inline options object
 *    (e.g. `use({ env? })`) fails the pin even though TypeScript allows
 *    structural assignment. A frozen branch nothing serves (a literal dropped
 *    from a union, a removed branch whose discriminant or required member
 *    types conflict with every live branch) is narrowing, which `_t_` allows,
 *    and is skipped. `never` when every served branch kept its keys.
 *  - `_StrictSurface<T, P, EP>`: projects every method and constructor on `T`
 *    (and its 1-level namespace objects) into tuple-argument function types
 *    `(args: A) => R`, so TypeScript's own `strictFunctionTypes` checks
 *    parameters contravariantly with full fidelity (index signatures, rest
 *    tuples, `readonly`, `unknown`, callbacks, containers). Frozen nominal
 *    classes (`P`) and rewritten string enums (`EP`) are mapped via `_Swap` so
 *    additive class/enum growth stays compatible.
 */
const PIN_HELPER_TYPES = [
	'declare interface _ClsBrandRegistry {}',
	'type _ClsBrandKey = keyof _ClsBrandRegistry;',
	'type _AllKeys<T> = T extends unknown ? Exclude<keyof T, _ClsBrandKey> : never;',
	'type _NeverKeys<T> = Exclude<{ [K in keyof T]: [T[K]] extends [never] ? K : never }[keyof T], undefined>;',
	'type _Overlap<C, F> = C extends unknown ? ([C & F] extends [never] ? never : ' +
		'[_NeverKeys<C & F>] extends [never] ? C : never) : never;',
	'type _Served<C, F> = [Extract<C, F>] extends [never] ? _Overlap<C, F> : Extract<C, F>;',
	'type _KnownKeys<T> = { [K in Exclude<keyof T, _ClsBrandKey>]: string extends K ? never : ' +
		'number extends K ? never : symbol extends K ? never : K }[Exclude<keyof T, _ClsBrandKey>];',
	'type _SkipDeep<T> = 0 extends 1 & T ? true : [T] extends [never] ? true : ' +
		'T extends string | number | boolean | symbol | bigint | null | undefined | void | Date | RegExp | ' +
		'Promise<any> | Map<any, any> | Set<any> | WeakMap<any, any> | WeakSet<any> | readonly any[] | ' +
		'ArrayBuffer | ArrayBufferView ? true : false;',
	'type _ObjKeys<T> = T extends unknown ? (_SkipDeep<T> extends true ? never : _KnownKeys<T>) : never;',
	"type _IsPureArray<T extends readonly unknown[]> = number extends T['length'] ? " +
		"('0' extends keyof T ? false : true) : false;",
	'type _Overloads<T> = ' +
		'T extends { (...a: infer A1): infer R1; (...a: infer A2): infer R2; (...a: infer A3): infer R3; ' +
		'(...a: infer A4): infer R4; (...a: infer A5): infer R5; (...a: infer A6): infer R6 } ? ' +
		'((...a: A1) => R1) | ((...a: A2) => R2) | ((...a: A3) => R3) | ' +
		'((...a: A4) => R4) | ((...a: A5) => R5) | ((...a: A6) => R6) : ' +
		'T extends { (...a: infer A1): infer R1; (...a: infer A2): infer R2; ' +
		'(...a: infer A3): infer R3; (...a: infer A4): infer R4 } ? ' +
		'((...a: A1) => R1) | ((...a: A2) => R2) | ((...a: A3) => R3) | ((...a: A4) => R4) : ' +
		'T extends { (...a: infer A1): infer R1; (...a: infer A2): infer R2; (...a: infer A3): infer R3 } ? ' +
		'((...a: A1) => R1) | ((...a: A2) => R2) | ((...a: A3) => R3) : ' +
		'T extends { (...a: infer A1): infer R1; (...a: infer A2): infer R2 } ? ' +
		'((...a: A1) => R1) | ((...a: A2) => R2) : ' +
		'T extends (...a: infer A1) => infer R1 ? (...a: A1) => R1 : never;',
	'type _CtorOverloads<T> = ' +
		'T extends { new (...a: infer A1): infer R1; new (...a: infer A2): infer R2; ' +
		'new (...a: infer A3): infer R3; new (...a: infer A4): infer R4 } ? ' +
		'(new (...a: A1) => R1) | (new (...a: A2) => R2) | (new (...a: A3) => R3) | (new (...a: A4) => R4) : ' +
		'T extends { new (...a: infer A1): infer R1; new (...a: infer A2): infer R2; ' +
		'new (...a: infer A3): infer R3 } ? ' +
		'(new (...a: A1) => R1) | (new (...a: A2) => R2) | (new (...a: A3) => R3) : ' +
		'T extends { new (...a: infer A1): infer R1; new (...a: infer A2): infer R2 } ? ' +
		'(new (...a: A1) => R1) | (new (...a: A2) => R2) : ' +
		'T extends abstract new (...a: infer A1) => infer R1 ? abstract new (...a: A1) => R1 : never;',
	'type _DroppedTuple<FP extends readonly unknown[], CP extends readonly unknown[], D extends unknown[]> = ' +
		'FP extends readonly [] ? never : ' +
		'_IsPureArray<FP> extends true ? ' +
		'(FP extends readonly (infer FE)[] ? (CP extends readonly [] ? _ObjKeys<NonNullable<FE>> : ' +
		'unknown extends CP[number] ? never : _DroppedKeys<NonNullable<FE>, NonNullable<CP[number]>, D>) : never) : ' +
		'FP extends readonly [(infer F0)?, ...infer FR] ? ' +
		'(CP extends readonly [] ? _ObjKeys<NonNullable<F0>> | _DroppedTuple<FR, [], D> : ' +
		'_IsPureArray<CP> extends true ? ' +
		'(unknown extends CP[number] ? never : ' +
		'_DroppedKeys<NonNullable<F0>, NonNullable<CP[number]>, D>) | _DroppedTuple<FR, CP, D> : ' +
		'CP extends readonly [(infer C0)?, ...infer CR] ? ' +
		'(unknown extends C0 ? never : ' +
		'_DroppedKeys<NonNullable<F0>, NonNullable<C0>, D>) | _DroppedTuple<FR, CR, D> : never) : never;',
	'type _EvalDropped<D> = [D] extends [never] ? true : [D];',
	'type _PickDropped<R> = true extends R ? never : R extends [infer K] ? K : never;',
	'type _BivariantCall<CO, FO> = CO extends (...a: infer CP) => infer CR ? ' +
		'(FO extends (...a: infer FP) => infer FR ? ' +
		'({ _(...a: CP): CR } extends { _(...a: FP): FR } ? CO : never) : never) : never;',
	'type _BivariantCtor<CO, FO> = CO extends abstract new (...a: infer CP) => infer CR ? ' +
		'(FO extends abstract new (...a: infer FP) => infer FR ? ' +
		'({ _(...a: CP): CR } extends { _(...a: FP): FR } ? CO : never) : never) : never;',
	'type _ServedCall<CO, FO> = [Extract<CO, FO>] extends [never] ? _BivariantCall<CO, FO> : Extract<CO, FO>;',
	'type _ServedCtor<CO, FO> = [Extract<CO, FO>] extends [never] ? _BivariantCtor<CO, FO> : Extract<CO, FO>;',
	'type _EvalOverload<FP extends readonly unknown[], S, D extends unknown[]> = ' +
		'S extends (...args: infer CP) => any ? _EvalDropped<_DroppedTuple<FP, CP, D>> : never;',
	'type _EvalCtor<FP extends readonly unknown[], S, D extends unknown[]> = ' +
		'S extends abstract new (...args: infer CP) => any ? _EvalDropped<_DroppedTuple<FP, CP, D>> : never;',
	'type _DroppedOverloads<FO, CO, D extends unknown[]> = FO extends (...args: infer FP) => any ? ' +
		'([_ServedCall<CO, FO>] extends [never] ? never : ' +
		'_PickDropped<_EvalOverload<FP, _ServedCall<CO, FO>, D>>) : never;',
	'type _DroppedCtors<FO, CO, D extends unknown[]> = FO extends abstract new (...args: infer FP) => any ? ' +
		'([_ServedCtor<CO, FO>] extends [never] ? never : ' +
		'_PickDropped<_EvalCtor<FP, _ServedCtor<CO, FO>, D>>) : never;',
	'type _DroppedKeys<F, C, D extends unknown[] = [1, 1, 1]> = F extends unknown ? ' +
		'([_Served<C, F>] extends [never] ? never : unknown extends _Served<C, F> ? never : ' +
		'Exclude<keyof F, _ClsBrandKey | _AllKeys<_Served<C, F>>> | ' +
		'(D extends [unknown, ...infer Next] ? ' +
		'_DroppedOverloads<_Overloads<F>, _Overloads<_Served<C, F>>, Next> | ' +
		'_DroppedCtors<_CtorOverloads<F>, _CtorOverloads<_Served<C, F>>, Next> | ' +
		'(F extends readonly (infer FE)[] ? (_Served<C, F> extends readonly (infer CE)[] ? ' +
		'(unknown extends CE ? never : _DroppedKeys<NonNullable<FE>, NonNullable<CE>, Next>) : never) : never) | ' +
		'(_SkipDeep<F> extends true ? never : _SkipDeep<_Served<C, F>> extends true ? never : ' +
		'{ [K in _KnownKeys<F> & keyof _Served<C, F>]: ' +
		'(unknown extends _Served<C, F>[K] ? never : ' +
		'_DroppedKeys<NonNullable<F[K]>, NonNullable<_Served<C, F>[K]>, Next>) extends infer R ? ' +
		'R extends string | number ? `${K & (string | number)}.${R}` : never : never }' +
		'[_KnownKeys<F> & keyof _Served<C, F>]) : never)) : never;',
	'type _U2I<U> = (U extends any ? (k: U) => void : never) extends (k: infer I) => void ? I : never;',
	'type _LookupPair<T, P> = P extends [infer From, infer To] ? ' +
		'([keyof From] extends [never] ? never : [keyof T, keyof From] extends [keyof From, keyof T] ? ' +
		'([T, From] extends [From, T] ? [To] : never) : never) : never;',
	'type _LookupEnum<T, EP> = string extends T ? never : ' +
		'(EP extends [infer From, infer To] ? ([From] extends [T] ? [To, Exclude<T, From>] : never) : never);',
	'type _SwapCall<O, P, EP, D extends unknown[]> = O extends (...a: infer A) => infer R ? ' +
		'(...a: { [K in keyof A]: _Swap<A[K], P, EP, D> }) => _Swap<R, P, EP, D> : never;',
	'type _SwapCtor<O, P, EP, D extends unknown[]> = O extends abstract new (...a: infer A) => infer R ? ' +
		'abstract new (...a: { [K in keyof A]: _Swap<A[K], P, EP, D> }) => _Swap<R, P, EP, D> : never;',
	'type _SwapObj<T, P, EP, D extends unknown[]> = [Exclude<keyof T, _ClsBrandKey>] extends [never] ? ' +
		'unknown : { [K in keyof T as Exclude<K, _ClsBrandKey>]: _Swap<T[K], P, EP, D> };',
	'type _SwapBranch<T, P, EP, D extends unknown[]> = [_LookupPair<T, P>] extends [never] ? (' +
		'D extends [unknown, ...infer Next] ? (' +
		'[_Overloads<T>] extends [never] ? (' +
		'[_CtorOverloads<T>] extends [never] ? (' +
		'T extends Promise<infer U> ? Promise<_Swap<U, P, EP, Next>> : ' +
		'T extends Map<infer K, infer V> ? Map<_Swap<K, P, EP, Next>, _Swap<V, P, EP, Next>> : ' +
		'T extends Set<infer U> ? Set<_Swap<U, P, EP, Next>> : ' +
		'T extends ReadonlyMap<infer K, infer V> ? ReadonlyMap<_Swap<K, P, EP, Next>, _Swap<V, P, EP, Next>> : ' +
		'T extends ReadonlySet<infer U> ? ReadonlySet<_Swap<U, P, EP, Next>> : ' +
		'T extends readonly any[] ? { [K in keyof T]: _Swap<T[K], P, EP, Next> } : ' +
		'T extends string | number | boolean | symbol | bigint | null | undefined | void | Date | RegExp | ' +
		'ArrayBuffer | ArrayBufferView ? T : ' +
		'[Exclude<keyof T, _ClsBrandKey>] extends [never] ? T : ' +
		'{ [K in keyof T as Exclude<K, _ClsBrandKey>]: _Swap<T[K], P, EP, Next> }) : ' +
		'_U2I<_SwapCtor<_CtorOverloads<T>, P, EP, Next>> & _SwapObj<T, P, EP, Next>) : ' +
		'_U2I<_SwapCall<_Overloads<T>, P, EP, Next>> & _SwapObj<T, P, EP, Next>) : T) : ' +
		'_LookupPair<T, P> extends [infer R] ? R : T;',
	'type _Swap<T, P, EP = never, D extends unknown[] = [1, 1, 1, 1, 1, 1]> = ' +
		'0 extends 1 & T ? T : [T] extends [never] ? T : unknown extends T ? T : ' +
		'[P, EP] extends [never, never] ? T : ' +
		'[_LookupEnum<T, EP>] extends [never] ? (T extends unknown ? _SwapBranch<T, P, EP, D> : never) : ' +
		'D extends [unknown, ...infer Next] ? ' +
		'(_LookupEnum<T, EP> extends [infer To, infer Rest] ? To | _Swap<Rest, P, EP, Next> : T) : T;',
	'type _StrictCall<T, P, EP> = T extends (...a: infer A) => infer R ? ' +
		'(args: { [K in keyof A]: _Swap<A[K], P, EP> }) => R : never;',
	'type _StrictCtor<T, P, EP> = T extends abstract new (...a: infer A) => infer R ? ' +
		'(args: { [K in keyof A]: _Swap<A[K], P, EP> }) => R : never;',
	'type _StrictFns<T, P, EP> = [_Overloads<T>] extends [never] ? never : _U2I<_StrictCall<_Overloads<T>, P, EP>>;',
	'type _StrictCtors<T, P, EP> = ' +
		'[_CtorOverloads<T>] extends [never] ? never : _U2I<_StrictCtor<_CtorOverloads<T>, P, EP>>;',
	'type _StrictSurface<T, P = never, EP = never, D extends unknown[] = [1, 1]> = ' +
		'0 extends 1 & T ? unknown : [T] extends [never] ? never : ' +
		'T extends unknown ? (D extends [unknown, ...infer Next] ? (' +
		'_SkipDeep<T> extends true ? unknown : T extends (...a: any) => any ? unknown : ' +
		'{ [K in keyof T as K extends _ClsBrandKey ? never : string extends K ? never : ' +
		'number extends K ? never : symbol extends K ? never : K]: ' +
		'[NonNullable<T[K]>] extends [never] ? unknown : ' +
		'[_Overloads<NonNullable<T[K]>>] extends [never] ? ' +
		'([_CtorOverloads<NonNullable<T[K]>>] extends [never] ? _StrictSurface<NonNullable<T[K]>, P, EP, Next> : ' +
		'{ _ctors: _StrictCtors<NonNullable<T[K]>, P, EP>; ' +
		"_statics: _StrictSurface<Omit<NonNullable<T[K]>, 'prototype'>, P, EP, Next> }) : " +
		'_StrictFns<NonNullable<T[K]>, P, EP> }) : unknown) : never;',
].join('\n');

/**
 * Emit unique-symbol declaration-merging brands for frozen exported classes so
 * `_LookupPair` matches only the actual frozen class declaration and never an
 * unrelated inline object or interface that happens to share its public shape.
 * Each brand property is optional so covariant assignability (`_t_`, `_floor_v`)
 * still passes, and registered in `_ClsBrandRegistry` so key-retention helpers
 * ignore it.
 *
 * @param {string} modulePath - Module specifier of the frozen `.d.ts`.
 * @param {{ declName: string, brandId: string }[]} entries - Frozen class declarations.
 * @returns {string[]} Generated TypeScript lines.
 */
function classBrandLines(modulePath, entries) {
	if (entries.length === 0) return [];
	const lines = [];
	for (const { brandId } of entries) {
		lines.push(`declare const _cls_${brandId}: unique symbol;`);
	}
	lines.push('declare interface _ClsBrandRegistry {');
	for (const { brandId } of entries) {
		lines.push(`\treadonly [_cls_${brandId}]: true;`);
	}
	lines.push('}');
	lines.push(`declare module '${modulePath}' {`);
	for (const { declName, brandId } of entries) {
		lines.push(`\tinterface ${declName} { readonly [_cls_${brandId}]?: true; }`);
	}
	lines.push('}');
	return lines;
}

/**
 * The four assertions of one type pin. Generic floors are applied at the
 * frozen arity (`<any, …>`): a bare generic is TS2314, and an arity change
 * surfaces as one here.
 *
 *  - `_t_`: the live type must be assignable to the frozen one. This catches
 *    a removed or narrowed required member, but not a removed OPTIONAL one:
 *    `{ id: string }` still assigns to `{ id: string; label?: string }`.
 *  - `_k_`: the live type must keep every key the frozen one declares, across
 *    every branch of a union. Both sides map their keys to themselves with
 *    optionality removed, so a key the live type dropped is a missing
 *    required property; keys the live type added are extra properties, which
 *    assignment allows.
 *  - `_b_`: each frozen branch the live type serves must keep its own keys.
 *    `_k_` pools the keys of all branches, so an optional key removed from one
 *    branch while another branch still declares it passes there; here the live
 *    branches that serve that frozen branch (`_Served`) must still declare it,
 *    and the error names the key.
 *  - `_n_`: method and constructor parameters are checked contravariantly via
 *    `_StrictSurface`, so method-parameter bivariance cannot hide narrowing a
 *    parameter or an exported input interface (optional -> required, string -> literal).
 *
 * @param {string} name - The exported type name (the `Current_` import).
 * @param {string} alias - The pin's fragment from assignPinAliases.
 * @param {number} arity - The type parameter count the declaring floor froze.
 * @param {{ fPairs: string, cPairs: string, ePairs: string }} [strictMaps] - Optional class/enum swap type names.
 * @returns {string[]} The generated lines.
 */
function typeFloorLines(name, alias, arity, strictMaps) {
	const args = arity > 0 ? `<${new Array(arity).fill('any').join(', ')}>` : '';
	const frozen = `Frozen_${alias}${args}`;
	const current = `Current_${name}${args}`;
	const fStrict = strictMaps ? `${frozen}, ${strictMaps.fPairs}` : frozen;
	const cStrict = strictMaps ? `${current}, ${strictMaps.cPairs}, ${strictMaps.ePairs}` : current;
	return [
		`const _t_${alias}: ${frozen} = {} as ${current};`,
		`void _t_${alias};`,
		`const _k_${alias}: { [K in _AllKeys<${frozen}>]-?: K } = {} as { [K in _AllKeys<${current}>]-?: K };`,
		`void _k_${alias};`,
		`const _b_${alias}: [_DroppedKeys<${frozen}, ${current}>] extends [never] ? true : ` +
			`_DroppedKeys<${frozen}, ${current}> = true;`,
		`void _b_${alias};`,
		`const _n_${alias}: _StrictSurface<${fStrict}> = {} as _StrictSurface<${cStrict}>;`,
		`void _n_${alias};`,
	];
}

// =============================================================================
// RELEASED-FLOOR IMMUTABILITY
// =============================================================================
//
// The regen check proves the DERIVED files (barrels, conformance file) match
// the floors in the tree. It cannot see an edit to a floor itself: a floor and
// the live surface edited together regenerate byte-identical derived files and
// still pass tsc. Immutability is therefore checked against a trusted base
// revision: every floor the base holds, except the one keyed to the tree's own
// package MAJOR.MINOR (the in-progress floor a re-freeze replaces), must be in
// the tree unchanged.

/**
 * Read every floor file of a versions directory in the working tree.
 *
 * @param {string} versionsDir - The contract/versions directory.
 * @returns {Map<string, string>} key -> file text.
 */
function readFloorsIn(versionsDir) {
	const floors = new Map();
	for (const key of listFrozenKeys(versionsDir)) {
		floors.set(key, fs.readFileSync(path.join(versionsDir, `v${key}.d.ts`), 'utf8'));
	}
	return floors;
}

/**
 * Read every floor file of a versions directory as a git revision holds it.
 *
 * @param {string} repoRoot - The git work tree root.
 * @param {string} versionsRel - The versions directory relative to repoRoot, '/'-separated.
 * @param {string} rev - A commit or tree (e.g. 'HEAD^1', 'origin/develop').
 * @returns {Map<string, string>} key -> file text at that revision (empty when it has no floors).
 * @throws {Error} When git cannot resolve the revision.
 */
function readFloorsAt(repoRoot, versionsRel, rev) {
	const git = (args) => execFileSync('git', args, { cwd: repoRoot, encoding: 'utf8', maxBuffer: 256 * 1024 * 1024 });
	// Step 1: the revision must exist (a shallow clone without it is an error,
	// not a pass). It is resolved ONCE to its tree id, and every read below
	// names that id: a ref that moves between the listing and the reads would
	// otherwise mix two commits
	let tree;
	try {
		tree = git(['rev-parse', '--verify', '--quiet', `${rev}^{tree}`]).trim();
	} catch {
		tree = '';
	}
	if (!tree) {
		throw new Error(`git cannot resolve '${rev}'; fetch it first (CI: fetch-depth 2 for HEAD^1)`);
	}
	// Step 2: the floor files that tree holds, read as committed
	const floors = new Map();
	const listing = git(['ls-tree', '--name-only', tree, '--', `${versionsRel}/`]);
	for (const file of listing.split('\n').filter(Boolean)) {
		const m = /\/v(\d+\.\d+)\.d\.ts$/.exec(file);
		if (m) floors.set(m[1], git(['show', `${tree}:${file}`]));
	}
	return floors;
}

/**
 * The released floors a tree changed or removed, against a trusted base.
 *
 * A floor is released once the package version has moved past its minor, so
 * every floor of the base is checked except the one keyed to the tree's own
 * package MAJOR.MINOR. A floor the base does not hold is new and not checked.
 * Text is compared with line endings normalized.
 *
 * @param {Map<string, string>} baseFloors - key -> floor text at the base.
 * @param {Map<string, string>} treeFloors - key -> floor text in the tree.
 * @param {string} inProgressKey - The tree's package floor key.
 * @returns {{key: string, change: 'changed'|'removed'}[]} The edited released floors, ascending.
 */
function releasedFloorEdits(baseFloors, treeFloors, inProgressKey) {
	const edits = [];
	for (const key of [...baseFloors.keys()].sort(compareKeys)) {
		if (key === inProgressKey) continue;
		if (!treeFloors.has(key)) {
			edits.push({ key, change: 'removed' });
		} else if (normalizeEol(treeFloors.get(key)) !== normalizeEol(baseFloors.get(key))) {
			edits.push({ key, change: 'changed' });
		}
	}
	return edits;
}

module.exports = {
	BEGIN,
	END,
	DECISION_NOTE,
	keyFromVersion,
	majorOf,
	compareKeys,
	listFrozenKeys,
	floorsOfMajor,
	floorsNewerThan,
	idFor,
	normalizeEol,
	extractBundleBody,
	assignPinAliases,
	classBrandLines,
	typeFloorLines,
	PIN_HELPER_TYPES,
	readFloorsIn,
	readFloorsAt,
	releasedFloorEdits,
};
