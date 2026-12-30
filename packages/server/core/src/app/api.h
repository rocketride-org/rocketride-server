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

namespace rocketride::app {

class CmdLine;

[[noreturn]] void quickExit(int code = 0) noexcept;
ROCKETRIDE_CORE_API CmdLine &cmdline() noexcept;
int argc() noexcept;
const char **argv() noexcept;
const std::vector<Text> &args() noexcept;
bool elevated() noexcept;

//-----------------------------------------------------------------------------
/// @details
///		Whether this process runs HOSTED, serving accounts that are not its
///		operator's: the server is started `--saas` and its tasks `--hosted`,
///		and neither can be removed by a pipeline (a pipeline's own copy of
///		an option the engine sets is not passed on). Read from the command
///		line, so nothing a task carries can change the answer.
///
///		Asked by the rules that hold only where a caller is a tenant - the
///		process's dumpable flag, and the refusal of the engine's `$ENV[...]`
///		macro in a task's JSON - and declared here, beside args(), because
///		it was a file-local copy in the Linux platform's init and a second
///		copy elsewhere would be one more place to disagree
//-----------------------------------------------------------------------------
ROCKETRIDE_CORE_API bool hosted() noexcept;

//-----------------------------------------------------------------------------
/// @details
///		The folder of node sources this process was started with:
///		`--nodes=<folder>` on the command line, or RR_NODES=<folder> in its
///		environment (for a test binary, whose command line belongs to its
///		test runner). The folder holds one folder per node, and is named
///		`nodes` (a node imports as nodes.<name>), such as a source tree's
///		nodes/src/nodes. A node found there is used before one installed
///		beside the engine. Empty when the option is not given: every node
///		then comes from the installed nodes folder, as in an image. The
///		server passes the option on to the runs it starts.
///		Two places ask: Python's path setup (the folder's parent goes on
///		the path) and the services scan (the folder is scanned first)
//-----------------------------------------------------------------------------
ROCKETRIDE_CORE_API file::Path nodesSourceDir() noexcept;

//-----------------------------------------------------------------------------
/// @details
///		SEALS THE ENVIRONMENT AGAINST EXPANSION, once and for the whole
///		process. Called at the end of a hosted engine's own start, after the
///		command line, the user file's variables and the paths have been read.
///
///		WHY A PROCESS-WIDE LATCH AND NOT A SCOPE. `$ENV[...]` is read in one
///		function, `util::Vars` expandEnvInplace, but that function is reached
///		from eleven callers - the two tree expansions, `Vars::add`, the
///		static one-key helpers used for URL paths and batch ids, a node's own
///		path expansion, and `engLib.expand`, which is bound into every node's
///		Python. Two of those run on threads a task cannot promise to reach,
///		so a scope carried per thread cannot make the guarantee true. A latch
///		read in the one function that does the reading covers every caller
///		and every thread by construction.
///
///		NOTHING LEGITIMATE IS LOST. Every expansion after a hosted engine's
///		start is a `%name%` substitution - batch ids, URL path keys,
///		`%execPath%` through the binding - and the latch leaves that step
///		untouched. The engine's own configuration with a macro in it is read
///		during start, before this is called
//-----------------------------------------------------------------------------
ROCKETRIDE_CORE_API void sealEnvironment() noexcept;

//-----------------------------------------------------------------------------
/// @details
///		Whether the environment has been sealed. Read without a lock on
///		every expansion, so it is an atomic that only ever goes one way
//-----------------------------------------------------------------------------
ROCKETRIDE_CORE_API bool environmentSealed() noexcept;

int detectExecPath() noexcept;

#if ROCKETRIDE_PLAT_WIN
void installCrashHandlers() noexcept;

int bootstrap(int argc, const Utf16Chr **argv, std::error_code (*entry)()) noexcept;
#else
int bootstrap(int argc, const char **argv, std::error_code (*entry)()) noexcept;
#endif

ROCKETRIDE_CORE_API file::Path execPath(bool stripExec = false) noexcept;
inline auto execDir() noexcept { return execPath(true); }
const file::Path &projectDir() noexcept;

// The server's own source tree under a dev build's project directory:
// <project>/rocketride-server when the project holds the server as that
// submodule, else <project> itself; empty for an empty project. The one place
// this rule is decided (python/init.cpp's paths)
file::Path serverSourceDir(const file::Path &project) noexcept;

TextView buildHash() noexcept;
TextView buildStamp() noexcept;
Text projectVersion() noexcept;

}  // namespace rocketride::app
