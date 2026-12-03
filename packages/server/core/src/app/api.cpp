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

#include <core.h>
#include "version.h"

namespace rocketride::app {

//-------------------------------------------------------------------------
/// @details
///		The option registry, defined here so the process has exactly one
///	@returns
///		The registry
//-------------------------------------------------------------------------
Options &Options::get() noexcept {
    static Options options;
    return options;
}


// Exit quickly without deconstructing globals
void quickExit(int code) noexcept {
#if ROCKETRIDE_PLAT_MAC
    _exit(code);
#else
    std::quick_exit(code);
#endif
}

// Return the CmdLine that was used during startup of this application
// instance
CmdLine &cmdline() noexcept {
    static CmdLine s_cmdline;
    return s_cmdline;
}

// Accesses our global command-line argument count
int argc() noexcept { return cmdline().argc(); }

// Accesses our global command-line argument vector
const char **argv() noexcept { return cmdline().argv(); }

// Accesses our global command-line argument count
const std::vector<Text> &args() noexcept { return cmdline().args(); }

// The same test the Linux platform's init has long made, lifted here so there
// is one of it: the server is started --saas, its tasks --hosted
bool hosted() noexcept {
    for (const auto &arg : args())
        if (arg == "--saas" || arg == "--hosted") return true;
    return false;
}

// The folder of node sources the process is started with: --nodes=<folder>
static Opt NodesSource{"--nodes"};

// The option, or RR_NODES for a process whose command line is not its own
// to extend (a test binary under its test runner): see api.h
file::Path nodesSourceDir() noexcept {
    Text named = NodesSource.val();
    if (!named) named = plat::env("RR_NODES");
    if (!named) return {};
    // One spelling for every reader, whatever folder the process is in: a
    // relative folder is taken from where this process was started, since a
    // run the server starts has another working folder and is handed this
    // value as it stands
    file::Path path{named};
    if (path.isRelative()) path = file::cwd() / path;
    return path.resolve();
}

// One way, process wide, and read on every expansion. See api.h for why this
// is a latch rather than a scope carried per thread
static std::atomic<bool> s_envSealed{false};

void sealEnvironment() noexcept { s_envSealed.store(true); }

bool environmentSealed() noexcept { return s_envSealed.load(); }

// Returns the absolute path to the application executable
file::Path execPath(bool stripExec) noexcept {
    return cmdline().execPath(stripExec);
}

// Returns the project root if we're running from a dev build,
// otherwise returns an empty path
const file::Path &projectDir() noexcept {
    static auto s_projectDir = [&]()->file::Path {
        auto execDir = execPath(true);
        if (execDir.count() < 2
                || execDir[execDir.count() - 2] != "dist"
                || execDir[execDir.count() - 1] != "server")
            return {};

        auto projectDir = (execDir / ".." / "..").resolve();
        return projectDir;
    }();
    return s_projectDir;
}

// The server's own source tree under a project: its rocketride-server
// submodule when the project holds one, else the project itself
file::Path serverSourceDir(const file::Path &project) noexcept {
    if (!project) return {};
    auto subModule = project / "rocketride-server";
    if (file::exists(subModule)) return subModule;
    return project;
}

// Returns the global build hash set at compilation time, this hash is
// the git revision in the engine repo

TextView buildHash() noexcept {
#if defined(ROCKETRIDE_BUILD_HASH_SHORT)
    return ROCKETRIDE_BUILD_HASH_SHORT;
#else
    return {};
#endif
}

// Returns the global build hash set at compilation time
TextView buildStamp() noexcept {
#if defined(ROCKETRIDE_BUILD_STAMP)
    return ROCKETRIDE_BUILD_STAMP;
#else
    return {};
#endif
}

// Returns the CMAKE project version
Text projectVersion() noexcept {
    std::vector<TextView> versionComponents;
#if defined(CMAKE_PROJECT_VERSION_MAJOR)
    versionComponents.push_back(CMAKE_PROJECT_VERSION_MAJOR);
#if defined(CMAKE_PROJECT_VERSION_MINOR)
    versionComponents.push_back(CMAKE_PROJECT_VERSION_MINOR);
#if defined(CMAKE_PROJECT_VERSION_PATCH)
    versionComponents.push_back(CMAKE_PROJECT_VERSION_PATCH);
#if defined(CMAKE_PROJECT_VERSION_TWEAK)
    versionComponents.push_back(CMAKE_PROJECT_VERSION_TWEAK);
#endif
#endif
#endif
#endif
    return string::concat(versionComponents, "."_tv);
}

// One startup sequence for every entry point, over the platform's argv type
#if ROCKETRIDE_PLAT_WIN
int bootstrap(int argc, const Utf16Chr **argv, std::error_code (*entry)()) noexcept
#else
int bootstrap(int argc, const char **argv, std::error_code (*entry)()) noexcept
#endif
{
    // Set the global commandline
    cmdline() = {argc, argv};

    // Ready the core, which resolves the exec path and installs the crash
    // handlers on the way up
    auto initScope = ::rocketride::init();
    if (!initScope) return initScope.check().plat();

    // Call the entry with blocking and translation of exceptions to errors
    auto res = error::call(_location, [&] { return entry().value(); });

    if (!res) return res.ccode().plat();
    return *res;
}

}  // namespace rocketride::app
