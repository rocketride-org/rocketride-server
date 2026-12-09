// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// FORMAT CATEGORY TESTS - the label a person reads for a stored category.
// The stored value stays the key; only the label changes.
// =============================================================================

/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import { formatCategory } from './formatCategory';

/** The stored `pipeline` category reads "Agents", whatever case the manifest wrote it in. */
test('the stored category pipeline reads "Agents"', () => {
	// The product's word for a published pipeline is agent; the stored word stays pipeline
	assert.equal(formatCategory('pipeline'), 'Agents');
	// Manifests may write it in any case, and every spelling reads the same
	assert.equal(formatCategory('Pipeline'), 'Agents');
	assert.equal(formatCategory('PIPELINE'), 'Agents');
});

/** Object built-ins are not labels: a category named after one reads as any other word. */
test('a category named after an object built-in reads as its word', () => {
	// Only the table's own entries are labels, never what an object inherits
	assert.equal(formatCategory('constructor'), 'Constructor');
	assert.equal(formatCategory('__proto__'), '__proto__');
});
