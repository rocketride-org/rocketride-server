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
// ASK BAR — a question in, Cypher to review out (graph/ask.ts); nothing runs
// =============================================================================

import React from 'react';
import { AskBar as SharedAskBar } from 'shared/explorer';
import type { AskBarWording } from 'shared/explorer';
import type { GraphSession } from '../connect';
import { ASK_CONTEXT_TEXT, askForDraft } from '../graph/ask';

const WORDING: AskBarWording = {
	inputLabel: 'Ask the graph node to write Cypher',
	placeholder: 'Ask in plain words, e.g. movies Tom Hanks acted in',
	asking: 'Asking the graph node for Cypher',
	askTitle: 'The node writes Cypher for the question; it goes into the editor and nothing runs',
	emptyReason: 'Type a question first',
	context: ASK_CONTEXT_TEXT,
	replyLabel: {
		refused: 'The node did not return Cypher:',
		answer: 'The node answered in words instead of Cypher:',
		failed: 'Ask failed (the node may have no LLM connected):',
	},
};

/** Props for the {@link AskBar} component. */
export interface AskBarProps {
	/** The connection the question is about. */
	session: GraphSession;
	/** Put the node's Cypher into the editor, with the question asked. */
	onDraft: (cypher: string, question: string) => void;
}

/**
 * The Ask bar. Usable Cypher goes to `onDraft`; Run is the editor's own Run.
 *
 * @param props - {@link AskBarProps}.
 * @returns The bar.
 */
export const AskBar: React.FC<AskBarProps> = ({ session, onDraft }) => <SharedAskBar scope={session} wording={WORDING} ask={(question, current) => askForDraft(session, question, current, onDraft)} />;

export default AskBar;
