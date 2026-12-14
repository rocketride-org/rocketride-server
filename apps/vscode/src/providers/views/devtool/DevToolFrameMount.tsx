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
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * DevToolFrameMount — a store app's devToolFrame on its own app's prefs.
 *
 * A VS Code webview has no shell prefs accessor, so a bare frame's usePrefs
 * is a no-op and it persists nothing. Mounted here, the frame reads and
 * writes `app:<appId>` — the partition the full app writes — through this
 * webview's mirror of the extension host's prefs.
 */

import React from 'react';
import type { DevToolProps } from 'shell';
import { ToolPrefsProvider, toolPrefsStore } from 'shared/tools/core/ToolPrefsProvider';

/** What DevToolWebview mounts: the tool's app id, its frame and the frame's props. */
export type DevToolFrameMountProps = DevToolProps & {
	/** The tool's app id (its prefs partition is `app:<appId>`). */
	appId: string;
	/** The tool's devToolFrame. */
	Frame: React.ComponentType<DevToolProps>;
};

/**
 * Mounts a tool's devToolFrame under its app's mirrored prefs.
 *
 * @param props - The app id, the frame and the frame's DevToolProps.
 * @returns The mounted frame.
 */
export function DevToolFrameMount({ appId, Frame, ...frameProps }: DevToolFrameMountProps): React.ReactElement {
	return (
		<ToolPrefsProvider store={toolPrefsStore(appId)}>
			<Frame {...frameProps} />
		</ToolPrefsProvider>
	);
}
