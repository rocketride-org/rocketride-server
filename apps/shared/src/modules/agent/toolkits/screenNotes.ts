// MIT License
//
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
// SCREEN NOTES — faults a saved screen's text shows, said in the save's own result
// =============================================================================

/**
 * The type check and the build pass a screen that the shell then shows badly: the shell hides
 * whatever is taller than the window unless the app's own root scrolls, and a pipeline imported
 * from outside the app's folder is not packed with it. The save that wrote such a file says so.
 * Only what the text proves is reported; how the screen looks is check_app's and use_app's to find.
 */

/** Anything that settles how the screen fits: a scrolling style, a class a stylesheet may give one, or a canvas that is drawn to fit. */
const MAY_SCROLL = /overflow[\w-]*\s*:\s*['"`]?(auto|scroll)|className=|<canvas\b/;

/** A screen file: the app's own .tsx files under src/. */
const SCREEN_FILE = /^apps\/[^/]+\/src\/.+\.tsx$/;

/**
 * The notes for a saved file.
 *
 * @param path - The saved file's workspace path.
 * @param source - Its content.
 * @returns The text to append to the save's result, or '' for a file that is no screen or shows neither fault.
 */
export function screenNotes(path: string, source: string): string {
	if (!SCREEN_FILE.test(path)) return '';
	const notes: string[] = [];
	if (/<AppLayout\b/.test(source) && !MAY_SCROLL.test(source)) notes.push("Nothing in this file scrolls, and the shell hides whatever is taller than the window. Unless a child scrolls, give the root div under AppLayout flex: 1, minHeight: 0, overflowY: 'auto'.");
	// step: an import that climbs past the app's own folder; a file's depth below it is how far up it may go
	const depth = path.split('/').length - 3;
	const climbs = [...source.matchAll(/from\s+['"`]((?:\.\.\/)+)/g)].some((m) => m[1].length / 3 > depth);
	if (climbs) notes.push("It imports a file from outside the app's folder, which is not packed with the app. Keep what it needs, pipelines included, inside this app's folder.");
	return notes.length ? `\n\nScreen notes, check these:\n${notes.map((n) => `- ${n}`).join('\n')}` : '';
}
