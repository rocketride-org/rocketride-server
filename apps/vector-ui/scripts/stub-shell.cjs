// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test preload: stubs the 'shell' platform module.
 *
 * At runtime the shell arrives through the Module Federation share scope. In
 * the test runner the specifier resolves to the shell's source, whose barrel
 * imports stylesheets node cannot load. The stub is inert on purpose: a named
 * import is undefined, so a test that depends on shell behaviour fails.
 * `commonStyles` is the exception, because modules spread its fragments while
 * they load. Loaded via `--require`, before tsx resolves the test files.
 */

const Module = require('module');

const stub = {
	// Any style-fragment lookup yields an empty, spreadable object.
	commonStyles: new Proxy({}, { get: () => ({}) }),
};

const origLoad = Module._load;
Module._load = function (request, parent, isMain) {
	if (request === 'shell') return stub;
	return origLoad.call(this, request, parent, isMain);
};
