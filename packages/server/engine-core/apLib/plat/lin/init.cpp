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

#include <apLib/ap.h>

#include <sys/prctl.h>

namespace ap::plat::lin {

namespace {

/// The developer's opt-out: an engine that keeps its dumpable flag
const char *const DumpableEnv = "RR_DUMPABLE";

/// Whether the engine runs hosted: the server is started --saas, its tasks
/// --hosted, and neither can be removed by a pipeline. The test moved to
/// application::hosted() when a second rule needed it; this name is kept so
/// the call sites below read as they did
bool hosted() noexcept { return application::hosted(); }

//-----------------------------------------------------------------------------
/// @details
///		Clear the process's dumpable flag. A dumpable process that
///		dies of a core-dumping signal (a crash, and a fatality once a
///		fatality handler is up, end in abort()) is
///		dumped by the kernel to the host's core_pattern, whatever the engine
///		was asked: to a file when RLIMIT_CORE allows, and through a piped
///		pattern (systemd-coredump, apport, WSL) whatever RLIMIT_CORE says.
///		That dump is the engine's whole memory, and the process is held
///		until it has been streamed, so its crash frame came seconds before
///		its exit and was refused. Cleared, no core is made and abort() ends
///		the process at once. Crashpad (--dumps) still writes its own dump:
///		it sets the flag for the dump and clears it again.
///
///		The flag also makes /proc/<pid>/{environ,fd,io,maps,mem,...}
///		root-only and stops a same-user debugger or profiler attaching.
///		RR_DUMPABLE=1 keeps it for a developer; never for a hosted engine
//-----------------------------------------------------------------------------
void closeDumpable() noexcept {
    const bool keep = !hosted() && plat::env(DumpableEnv) == "1";
    if (keep) {
        LOG(Init, DumpableEnv,
            "=1: the engine stays dumpable (kernel core dumps, same-user "
            "debuggers and /proc reads)");
        return;
    }
    if (::prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0)
        LOG(Error,
            "prctl(PR_SET_DUMPABLE, 0) failed; the engine stays dumpable",
            errno);
}

}  // namespace

void init() noexcept {
    // Not dumpable from the start, before Crashpad, which reads the
    // flag as it starts
    closeDumpable();

    // Crashpad starts once, as early as possible, so a fault during startup is
    // still caught -- no re-register when the per-task dump location changes
    // (unlike Breakpad).
    minidumpRegister();

    // Claim the system libstdc++ before anything else can. Its locale facet ids
    // (std::num_put<char>::id and the other 159) are STB_GNU_UNIQUE, which glibc
    // binds process-wide to the first definer, RTLD_LOCAL or not. The engine runs
    // on libc++, so nothing claims them until a JNI library with a statically
    // linked libstdc++ of its own arrives -- Tika's prebuilt lib7-Zip-JBinding.so
    // exports 398 such symbols -- and then that copy's numbering wins. The system
    // runtime's facet table is left renumbered, and the next GCC-built code to
    // format a number through std::ostream (torch, on import) reaches a facet
    // that is not there and faults at 0x20.
    //
    // Fails open: a host without libstdc++.so.6 cannot load GCC-built code either,
    // so there is nothing to protect.
    if (!::dlopen("libstdc++.so.6", RTLD_NOW | RTLD_GLOBAL))
        LOG(Init, "libstdc++.so.6 not preloaded:", ::dlerror());
}

void deinit() noexcept { minidumpDeregister(); }

}  // namespace ap::plat::lin
