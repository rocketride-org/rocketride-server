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

/** A category with its own label reads that label; any other reads as its word capitalised. */
test('other categories keep their labels', () => {
	// An acronym has its own label rather than a capitalised word
	assert.equal(formatCategory('ai'), 'AI');
	// A compound word has its own label, with the space a person reads, in any case
	assert.equal(formatCategory('devtool'), 'Dev Tool');
	assert.equal(formatCategory('DevTool'), 'Dev Tool');
	// Every other category reads as its stored word with a capital first letter
	assert.equal(formatCategory('tools'), 'Tools');
	assert.equal(formatCategory('pipelines'), 'Pipelines');
});

/** Object built-ins are not labels: a category named after one reads as any other word. */
test('a category named after an object built-in reads as its word', () => {
	// Only the table's own entries are labels, never what an object inherits
	assert.equal(formatCategory('constructor'), 'Constructor');
	assert.equal(formatCategory('__proto__'), '__proto__');
});
