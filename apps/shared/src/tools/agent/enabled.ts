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

/**
 * Whether the Agent surface ships in this build. On: the tab runs the real
 * agent. #3378 turned it off while the tab's transport was a stub that
 * answered "TO DO".
 *
 * Off hides every user-facing entry point: the builtin tool registration
 * (strip tab, Dev Tools row, pins), rocket-ui's rail container, the
 * empty-workspace Agent tab, and restored agent tabs. Saved sessions under
 * .agents/ are left on disk and reappear when this is on.
 *
 * A saved devToolPins list that lacks builtin.agent (a strip arranged while
 * this was off, or a list the VS Code host wrote, which never includes it)
 * leaves the Agent out of that strip. rocket-ui's useDevToolPins runs a
 * ONE-TIME migration (restorePinOnce) that adds builtin.agent back to an
 * existing list once and records that it ran. Not a permanent "missing = enabled" rule: removing the id is the only way
 * to disable a builtin, so that rule would make the Agent impossible to turn
 * off.
 */
export const AGENT_ENABLED = true;
