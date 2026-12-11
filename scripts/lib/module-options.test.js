/**
 * Module options: flags a task module declares, accepted for its own commands only.
 *
 * Run:
 *     node --test scripts/lib/module-options.test.js
 */

const { test } = require('node:test');
const assert = require('node:assert');

const { parseModuleArg, optionKey, resolveModuleOptions, describeModuleOptions } = require('./module-options');

/** A registry stand-in holding the given modules by name. */
function registryOf(modules) {
	const byName = new Map(modules.map((m) => [m.name, m]));
	return { has: (n) => byName.has(n), get: (n) => byName.get(n), names: () => [...byName.keys()] };
}

const K8S = {
	name: 'k8s',
	options: [
		{ name: 'ref', value: '<branch|hash>', description: 'The code to deploy' },
		{ name: 'server-ref', value: '<branch|hash>', description: 'Another server' },
		{ name: 'yes', description: 'Proceed without asking' },
	],
};
const SAAS = { name: 'saas' };
const OTHER = { name: 'other', options: [{ name: 'depth', value: '<n>' }] };
const REGISTRY = registryOf([K8S, SAAS, OTHER]);
const held = (...args) => args.map(parseModuleArg);
/** A run that names a command of the k8s module. */
const ON_K8S = [{ module: 'k8s' }];

test('an argument the builder does not know is held with its name and value', () => {
	assert.deepStrictEqual(parseModuleArg('--ref=feat/x'), { arg: '--ref=feat/x', name: 'ref', value: 'feat/x' });
	assert.deepStrictEqual(parseModuleArg('--yes'), { arg: '--yes', name: 'yes', value: null });
	// A value may hold ':' (which the parser otherwise reads as an action) and '='
	assert.strictEqual(parseModuleArg('--ref=a:b=c').value, 'a:b=c');
	assert.strictEqual(parseModuleArg('--ref=').value, '');
});

test('arguments of any other shape are not held, and stay the parser\'s to refuse', () => {
	for (const arg of ['-x', 'ref', 'k8s:deploy', '--', '--Ref=x', '--1ref', '--re f', '--ref_x=1']) {
		assert.strictEqual(parseModuleArg(arg), null, arg);
	}
});

test('a declared option with a value is accepted for its module\'s command, under its camelCase key', () => {
	const { values, errors } = resolveModuleOptions(held('--ref=main', '--server-ref=abc123'), ON_K8S, REGISTRY);
	assert.deepStrictEqual(errors, []);
	assert.deepStrictEqual(values, { ref: 'main', serverRef: 'abc123' });
	assert.strictEqual(optionKey('server-ref'), 'serverRef');
});

test('a declared bare flag is accepted as true', () => {
	const { values, errors } = resolveModuleOptions(held('--yes'), [{ module: 'k8s' }], REGISTRY);
	assert.deepStrictEqual(errors, []);
	assert.deepStrictEqual(values, { yes: true });
});

test('a flag no module declares is refused with the parser\'s own sentence', () => {
	const { values, errors } = resolveModuleOptions(held('--reff=main'), [{ module: 'k8s' }], REGISTRY);
	assert.deepStrictEqual(values, {});
	assert.deepStrictEqual(errors, ["Unknown argument '--reff=main'"]);
});

test("another module's option is refused for a command of a module that does not declare it", () => {
	const { values, errors } = resolveModuleOptions(held('--ref=main'), [{ module: 'saas' }], REGISTRY);
	assert.deepStrictEqual(values, {});
	assert.deepStrictEqual(errors, [
		"Unknown argument '--ref=main': it is an option of the k8s module, and this run names no command of it",
	]);
});

test('with no command at all, every held flag is refused', () => {
	const { errors } = resolveModuleOptions(held('--yes'), [], REGISTRY);
	assert.strictEqual(errors.length, 1);
	assert.match(errors[0], /^Unknown argument '--yes'/);
});

test('an option that takes a value is refused bare or empty, and a bare flag is refused with a value', () => {
	assert.deepStrictEqual(resolveModuleOptions(held('--ref'), [{ module: 'k8s' }], REGISTRY).errors, [
		'--ref needs a value: --ref=<branch|hash>',
	]);
	assert.deepStrictEqual(resolveModuleOptions(held('--ref='), [{ module: 'k8s' }], REGISTRY).errors, [
		'--ref needs a value: --ref=<branch|hash>',
	]);
	assert.deepStrictEqual(resolveModuleOptions(held('--yes=no'), [{ module: 'k8s' }], REGISTRY).errors, [
		'--yes takes no value: give it as --yes',
	]);
});

test("an option whose key the builder uses itself is refused, never overwriting the builder's own", () => {
	const registry = registryOf([{ name: 'k8s', options: [{ name: 'log-file', value: '<path>' }] }]);
	const { values, errors } = resolveModuleOptions(held('--log-file=x'), ON_K8S, registry, new Set(['logFile']));
	assert.deepStrictEqual(values, {});
	assert.deepStrictEqual(errors, ["--log-file is declared by the k8s module, but the builder uses 'logFile' itself"]);
});

test('every refused flag is reported, not only the first (the builder then stops before applying any)', () => {
	const { values, errors } = resolveModuleOptions(held('--ref=main', '--nope', '--depth=2'), ON_K8S, REGISTRY);
	assert.strictEqual(errors.length, 2);
	assert.deepStrictEqual(values, { ref: 'main' });
});

test('the help lists a module\'s declared options with their value form and description', () => {
	const lines = describeModuleOptions(K8S);
	assert.strictEqual(lines.length, 3);
	assert.match(lines[0], /^\s+--ref=<branch\|hash>\s+The code to deploy$/);
	assert.match(lines[2], /^\s+--yes\s+Proceed without asking$/);
	assert.deepStrictEqual(describeModuleOptions(SAAS), []);
});
