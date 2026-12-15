// node --test .claude/skills/verify-rocketride-mcp/bin/scores/
import test from 'node:test';
import assert from 'node:assert/strict';
import { aggregate, scoreQuestion } from './metrics.mjs';

const close = (a, b) => assert.ok(Math.abs(a - b) < 1e-9, `${a} != ${b}`);

test('a right answer first scores 1 everywhere', () => {
	assert.deepEqual(scoreQuestion(['a', 'x', 'y'], ['a']), { hit3: 1, recall10: 1, mrr: 1, ndcg10: 1, rank: 1 });
});

test('a right answer third is a hit at 3; fourth is not', () => {
	const third = scoreQuestion(['x', 'y', 'a'], ['a']);
	assert.equal(third.hit3, 1);
	close(third.mrr, 1 / 3);
	close(third.ndcg10, 1 / Math.log2(4));
	assert.equal(scoreQuestion(['x', 'y', 'z', 'a'], ['a']).hit3, 0);
});

test('recall and rank stop at 10; a repeated item keeps its first place', () => {
	const ranked = ['x', 'x', ...'bcdefghij'.split(''), 'a'];
	const s = scoreQuestion(ranked, ['a', 'b']);
	assert.equal(s.recall10, 0.5);
	close(s.mrr, 1 / 2);
	assert.equal(scoreQuestion([...'bcdefghijk'.split(''), 'a'], ['a']).mrr, 0);
	assert.equal(scoreQuestion([...'bcdefghijk'.split(''), 'a'], ['a']).rank, 11);
});

test('nDCG gives a partly right item half the gain, and an empty list zero', () => {
	// ideal: a (2) then b (1); got b then a
	const s = scoreQuestion(['b', 'a'], ['a'], ['b']);
	close(s.ndcg10, (1 + 2 / Math.log2(3)) / (2 + 1 / Math.log2(3)));
	assert.equal(s.hit3, 1);
	assert.deepEqual(scoreQuestion([], ['a']), { hit3: 0, recall10: 0, mrr: 0, ndcg10: 0, rank: null });
});

test('aggregate averages answerable questions; no-answer ones count as empty or not', () => {
	const agg = aggregate([
		{ answers: ['a'], also: [], ranked: ['a'] },
		{ answers: ['a'], also: [], ranked: ['x'] },
		{ answers: [], also: [], ranked: [] },
		{ answers: [], also: [], ranked: ['x'] },
		{ answers: [], also: [], ranked: [] },
	]);
	assert.equal(agg.questions, 2);
	assert.equal(agg.hit3, 0.5);
	assert.equal(agg.mrr, 0.5);
	assert.equal(agg.noAnswer, 3);
	close(agg.empty, 2 / 3);
});
