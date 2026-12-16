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
// SQL — SAVED QUERIES (named statements per connection, in workspace prefs)
// =============================================================================
//
// The shared saved-queries store (shared/explorer savedQueries.ts) with SQL's
// key and field: entries under `sql.savedQueries`, a map from endpoint key to
// a list of { id, name, sql, at }. The size cap counts the whole key, across
// connections. The key and the entry fields must never be renamed: that would
// orphan every user's saved queries.
// =============================================================================

import { createSavedQueriesStore } from 'shared/explorer';

/** SQL's saved-queries store. */
export const savedQueries = createSavedQueriesStore({ prefKey: 'sql.savedQueries', textField: 'sql', noun: 'statement', comment: '--', sizeAcross: 'all' });

export const { editSavedQueries, newSavedQuery } = savedQueries;

/** Where saved queries are stored, said plainly (as the history drawer does). */
export const SAVED_PRIVACY_NOTICE = 'Saved in your RocketRide workspace file on the server, not in this browser. Statements are stored as typed, including literal values, never their results.';
