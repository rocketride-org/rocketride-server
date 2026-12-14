/**
 * Module options - flags a task module declares for its own commands.
 *
 * The builder's parser knows a fixed set of flags. A module may declare more
 * in its tasks.js export:
 *
 *     options: [
 *         { name: 'ref', value: '<branch|hash>', description: 'The code to deploy' },
 *         { name: 'yes', description: 'Proceed without asking' },
 *     ]
 *
 * An entry with a `value` placeholder takes `--name=<value>`; one without is a
 * bare `--name` flag. A flag the builder itself does not know is held by the
 * parser (parseModuleArg) and resolved once the registry is loaded
 * (resolveModuleOptions): it is accepted only when a module whose command this
 * run names declares it, and lands in `options` under its camelCase name. Any
 * other flag is refused as the parser always refused it, so a typo still fails.
 */

/** An option name: lower case, digits and dashes, starting with a letter. */
const NAME = /^[a-z][a-z0-9-]*$/;

/**
 * A `--name` or `--name=value` argument the builder does not know, held for resolution.
 *
 * @param {string} arg - One command-line argument.
 * @returns {{arg: string, name: string, value: string|null}|null} The held flag, or null
 *     when the argument is not of that shape (left to the parser's own refusal).
 */
function parseModuleArg(arg) {
	if (typeof arg !== 'string' || !arg.startsWith('--')) return null;
	const body = arg.slice(2);
	const eq = body.indexOf('=');
	const name = eq < 0 ? body : body.slice(0, eq);
	if (!NAME.test(name)) return null;
	return { arg, name, value: eq < 0 ? null : body.slice(eq + 1) };
}

/**
 * The key an option's value is stored under in `options`: `server-ref` -> `serverRef`.
 *
 * @param {string} name - The option's name.
 * @returns {string} Its camelCase key.
 */
function optionKey(name) {
	return name.replace(/-([a-z0-9])/g, (_, c) => c.toUpperCase());
}

/**
 * The well-formed options a module declares; a malformed entry is left out.
 *
 * @param {object} mod - A registered module (its tasks.js export).
 * @returns {Array<{name: string, value?: string, description?: string}>} Its options.
 */
function declaredOptions(mod) {
	if (!mod || !Array.isArray(mod.options)) return [];
	return mod.options.filter((o) => o && typeof o.name === 'string' && NAME.test(o.name));
}

/**
 * Resolve the held flags against the options of the modules this run's commands belong to.
 *
 * @param {Array<{arg: string, name: string, value: string|null}>} held - Flags from parseModuleArg.
 * @param {Array<{module: string}>} requests - The run's commands, after global expansion.
 * @param {object} registry - The module registry (has, get, names).
 * @param {Set<string>} reserved - The builder's own option keys, which no module may take.
 * @returns {{values: object, errors: string[]}} The values to merge into `options`, keyed
 *     by optionKey, and one sentence per refused flag.
 */
function resolveModuleOptions(held, requests, registry, reserved = new Set()) {
	const values = {};
	const errors = [];
	const requested = [...new Set(requests.map((r) => r.module))].filter((m) => registry.has(m));
	for (const flag of held) {
		const owners = requested.filter((m) => declaredOptions(registry.get(m)).some((o) => o.name === flag.name));
		if (owners.length === 0) {
			const elsewhere = registry
				.names()
				.filter((m) => declaredOptions(registry.get(m)).some((o) => o.name === flag.name));
			const why = elsewhere.length
				? `: it is an option of the ${elsewhere.join(', ')} module, and this run names no command of it`
				: '';
			errors.push(`Unknown argument '${flag.arg}'${why}`);
			continue;
		}
		const decl = declaredOptions(registry.get(owners[0])).find((o) => o.name === flag.name);
		const key = optionKey(flag.name);
		if (reserved.has(key)) {
			errors.push(`--${flag.name} is declared by the ${owners[0]} module, but the builder uses '${key}' itself`);
			continue;
		}
		if (decl.value) {
			if (flag.value === null || flag.value === '') {
				errors.push(`--${flag.name} needs a value: --${flag.name}=${decl.value}`);
				continue;
			}
			values[key] = flag.value;
		} else {
			if (flag.value !== null) {
				errors.push(`--${flag.name} takes no value: give it as --${flag.name}`);
				continue;
			}
			values[key] = true;
		}
	}
	return { values, errors };
}

/**
 * The help lines for a module's declared options, indented under its commands.
 *
 * @param {object} mod - A registered module.
 * @returns {string[]} One line per option; none when it declares none.
 */
function describeModuleOptions(mod) {
	return declaredOptions(mod).map((o) => {
		const flag = o.value ? `--${o.name}=${o.value}` : `--${o.name}`;
		return `      ${flag.padEnd(28)} ${o.description || ''}`;
	});
}

module.exports = { parseModuleArg, optionKey, declaredOptions, resolveModuleOptions, describeModuleOptions };
