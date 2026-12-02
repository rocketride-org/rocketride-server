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

// =============================================================================
// TOOLS/CORE — host-agnostic tool plumbing (sidebar-as-controller)
// =============================================================================

// The comms layer (typed protocol maps, op calls, the host:connection system
// topic) lives in the shell now — import from 'shell': typedToolChannel,
// useToolState, useConnectionReady, createToolOpClient, createToolOpServer.
export { registerBuiltinTool, getBuiltinTools, getBuiltinTool, isBuiltinTool, builtinServesHost } from './registry';
export type { BuiltinTool, BuiltinToolRegistration, BuiltinManifest, BuiltinToolDescriptor } from './registry';
export { ToolHostProvider, useToolHost, createLoopbackPeer } from './ToolContext';
export type { BuiltinToolServices } from './ToolContext';
// THE one tool mount, for every host: hosts supply only the descriptor they
// resolved (see ToolMount's header) — never a mounting policy of their own.
export { ToolMount } from './ToolMount';
export type { IToolMountProps, ToolDescriptorSource, ToolDescriptorStatus } from './ToolMount';
export { ToolPrefsProvider, toolPrefsStore } from './ToolPrefsProvider';
export { useArmedToolPeers } from './useArmedToolPeers';
