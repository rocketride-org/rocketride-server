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

export * from './connection';
export * from './protocol';

/**
 * Rocket Builder's own app id: the partition its preferences are kept under.
 * It is not a billing id; Rocket Builder is free and sells nothing.
 */
export const PIPE_BUILDER_APP_ID = 'rocketride.pipeBuilder';

/**
 * The app that sells RocketRide's plans and token packs: the id its prices,
 * its checkout and the org's plan are asked for under. It mirrors the shell's
 * PLATFORM_APP_ID; the extension host does not import the shell barrel, so it
 * keeps its own.
 */
export const PLATFORM_APP_ID = 'rocketride.platform';
