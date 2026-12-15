// The retrieval scores (plan section 8, "Retrieval scores"): one ranked list per question, scored
// against the question's labels. `answers` are the right answers; `also` are partly right and
// count only toward nDCG, at half the gain. A question with no answers should get nothing back.

export const K_HIT = 3;
export const K = 10;

// Each item once, at its first place.
export function unique(items) {
	return [...new Set(items)];
}

// The scores of one answerable question's ranked list.
export function scoreQuestion(ranked, answers, also = []) {
	const list = unique(ranked);
	const right = new Set(answers);
	const gain = (item) => (right.has(item) ? 2 : also.includes(item) ? 1 : 0);
	const first = list.findIndex((item) => right.has(item));
	const top = list.slice(0, K);
	const dcg = top.reduce((sum, item, i) => sum + gain(item) / Math.log2(i + 2), 0);
	const ideal = [...answers.map(() => 2), ...also.filter((a) => !right.has(a)).map(() => 1)]
		.slice(0, K)
		.reduce((sum, g, i) => sum + g / Math.log2(i + 2), 0);
	return {
		hit3: first >= 0 && first < K_HIT ? 1 : 0,
		recall10: top.filter((item) => right.has(item)).length / right.size,
		mrr: first >= 0 && first < K ? 1 / (first + 1) : 0,
		ndcg10: ideal ? dcg / ideal : 0,
		rank: first >= 0 ? first + 1 : null,
	};
}

// The mean scores over a set's questions. `runs` is [{answers, also, ranked}]; a question with
// no answers counts only toward `empty`, the share of them that got nothing back.
export function aggregate(runs) {
	const answerable = runs.filter((r) => r.answers.length);
	const none = runs.filter((r) => !r.answers.length);
	const mean = (key) => (answerable.length ? answerable.reduce((s, r) => s + scoreQuestion(r.ranked, r.answers, r.also)[key], 0) / answerable.length : null);
	return {
		questions: answerable.length,
		hit3: mean('hit3'),
		recall10: mean('recall10'),
		mrr: mean('mrr'),
		ndcg10: mean('ndcg10'),
		noAnswer: none.length,
		empty: none.length ? none.filter((r) => unique(r.ranked).length === 0).length / none.length : null,
	};
}
