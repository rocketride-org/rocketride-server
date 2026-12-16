// =============================================================================
// MIT License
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

// =============================================================================
// ASK BAR — a question in, SQL to review out (sql/ask.ts); nothing runs
// =============================================================================

import React from 'react';
import { AskBar as SharedAskBar } from 'shared/explorer';
import type { AskBarWording } from 'shared/explorer';
import type { SqlEndpoint } from '../connect';
import { useSqlEnv } from '../sqlEnv';
import { useSqlPageNav } from '../pageNav';
import { announce } from '../a11y/announce';
import { ASK_CONTEXT_TEXT, askRefusal, askSeed, runAsk } from '../sql/ask';

const WORDING: AskBarWording = {
	inputLabel: 'Ask the database node to write SQL',
	placeholder: 'Ask in plain words, e.g. orders from the last 7 days',
	asking: 'Asking the database node for SQL',
	askTitle: 'The node writes SQL for the question; it opens in a new query and nothing runs',
	context: ASK_CONTEXT_TEXT,
	replyLabel: {
		refused: 'The node did not return SQL:',
		answer: 'The node answered in words instead of SQL:',
		failed: 'Ask failed (the node may have no LLM or no get_sql tool):',
	},
};

/**
 * The Ask bar. Usable SQL opens in a new query marked generated; Run there is
 * the editor's own Run, with its safety level and execute gate.
 *
 * @param props.endpoint - The connection the question is about.
 * @returns The bar.
 */
export const AskBar: React.FC<{ endpoint: SqlEndpoint }> = ({ endpoint }) => {
	const env = useSqlEnv();
	const pageNav = useSqlPageNav();
	return (
		<SharedAskBar
			wording={WORDING}
			refusal={askRefusal(endpoint, env.ready)}
			ask={async (question, current) => {
				const outcome = await runAsk(env.getSession(endpoint), question);
				if (!current()) return null;
				if (outcome.kind !== 'sql') return outcome;
				pageNav.openQuery(askSeed(question, outcome.sql));
				announce('The SQL opened in a new query. Nothing has run.');
				return null;
			}}
		/>
	);
};

export default AskBar;
