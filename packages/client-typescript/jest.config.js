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

// jest.config.js

// A CommonJS file Jest loads with Node: module and require are Node's
/* global module, require */
// eslint-disable-next-line @typescript-eslint/no-require-imports
const { MAX_TEST_WORKERS } = require('../../scripts/lib/test-workers');

module.exports = {
	preset: 'ts-jest',
	testEnvironment: 'node', // Use node environment for Node.js WebSocket testing
	testRunner: 'jest-jasmine2', // Required for jestreport.js
	roots: ['<rootDir>/tests'],
	testMatch: [
		'**/__tests__/**/*.+(ts|tsx|js)',
		'**/*.(test|spec).+(ts|tsx|js)'
	],
	transform: {
		'^.+\\.(ts|tsx)$': ['ts-jest', {
			useESM: true,
			tsconfig: 'tsconfig.json'
		}],
	},
	// transport-trace.js: a dropped test socket says when and why (tests only; the client runs as before)
	setupFilesAfterEnv: ['../../scripts/lib/jestreport.js', '<rootDir>/tests/transport-trace.js'],
	collectCoverageFrom: [
		'src/**/*.{ts,tsx}',
		'!src/**/*.d.ts',
		'!src/**/*.test.{ts,tsx}',
	],
	coverageDirectory: 'coverage',
	coverageReporters: ['text', 'lcov', 'html'],
	testTimeout: 120000, // 120 seconds for integration tests (CI runners can be slow)
	verbose: true,

	// At most MAX_TEST_WORKERS (scripts/lib/test-workers.js) worker processes, whatever the machine's core count
	maxWorkers: MAX_TEST_WORKERS,

	// Force Jest to exit after all tests complete even if there are still
	// open handles (e.g. WebSocket connections that failed to close).
	// This prevents the test runner from hanging indefinitely.
	forceExit: true,

	// Module name mapping for cleaner imports
	// Resolve ESM-style relative .js imports to TypeScript source files during tests
	moduleNameMapper: {
		'^(\\.\\.?/.*)\\.js$': '$1',
		'^@/(.*)$': '<rootDir>/src/$1',
	}
};
