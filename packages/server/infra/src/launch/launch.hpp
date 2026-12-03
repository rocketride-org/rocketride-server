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

#pragma once

//-----------------------------------------------------------------------------
// LAUNCH: the launch line
//
// The server keeps a launch's secrets out of the task file on disk: the
// egress token. It writes them as ONE JSON line on the engine's stdin right
// after spawn, and puts --launch-line on the command line and
// "launchLine": 1 in the task. The server's line carries the egress section
// only; the engine still reads an "env" section if a line holds one:
//
//     {"v":1,"egress":{<the egress section>}}\n
//
//  - read(): rocketride::init reads the line before the monitor, Python, the
//    stdin monitor or any node, so a child a node starts later inherits a
//    stdin that holds nothing of it. The read is bounded in size (MaxBytes)
//    and in time (TimeoutMs); the raw text is wiped once parsed.
//  - merge(): when the task loads (executeTask), the line's env becomes
//    the task's config.env, in memory only, and the pipeline then reads
//    the task as before. A task that says a line is due is refused
//    without one. The egress section is not copied into the task: it
//    stays held here for egress() below.
//  - egress(): the section, for the Python data server (engLib.launchEgress).
//
// No error and no log line carries a value of the line: the errors name the
// cause, the log names the size.
//-----------------------------------------------------------------------------

namespace rocketride::launch {

/// The cap on the line's JSON text, its newline not counted
/// (ai.constants.CONST_LAUNCH_LINE_MAX_BYTES): a change to one is a change
/// to both
inline constexpr size_t MaxBytes = 1024 * 1024;

/// How long the engine waits for the line on its stdin
/// (ai.constants.CONST_LAUNCH_LINE_TIMEOUT_MS)
inline constexpr int TimeoutMs = 10000;

/// The line's format version this engine reads (the server's
/// launcher.base.LAUNCH_LINE_VERSION, and the task's "launchLine")
inline constexpr int Version = 1;

/// Read the launch line from stdin, parse and hold it. Waits at most
/// TimeoutMs and reads at most MaxBytes (plus its newline); the error says
/// why the line is refused: it did not come, stdin closed, it is over the
/// cap, not JSON, not an object, of an unknown version, or more data
/// follows it. Never names a value
Error read() noexcept;

/// The size in bytes of the line read, its newline not counted; 0 with none
size_t size() noexcept;

/// The line held, parsed (a copy); null when none was read
json::Value line() noexcept;

/// The line's egress section (a copy); null when no line was read or it
/// carries none
json::Value egress() noexcept;

/// Merge the line into a task that says one is due ("launchLine"): its
/// egress section replaces the task's, its env becomes the task's
/// config.env. In memory only. A task without "launchLine" is left as it
/// is; one that has it is refused when the engine holds no line, when a
/// task before it took the line already, or when it names another version
Error merge(json::Value &task) noexcept;

/// Drop the line held, so a test can read another
void reset() noexcept;

}  // namespace rocketride::launch
