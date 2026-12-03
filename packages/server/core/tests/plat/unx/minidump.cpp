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

#include "test.h"

#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#include <cstdlib>
#include <filesystem>
#include <set>
#include <string>

namespace rocketride::plat {

// The .dmp files currently in the crash-dump directory.
static std::set<std::filesystem::path> dumpsIn(
    const std::filesystem::path &dir) {
    std::set<std::filesystem::path> out;
    std::error_code ec;
    if (!std::filesystem::exists(dir, ec)) return out;
    for (const auto &e : std::filesystem::directory_iterator(dir, ec))
        if (e.path().extension() == ".dmp") out.insert(e.path());
    return out;
}

// The dumps in `dir` once a crashed child's have landed. The child relocates
// its own dump before it dies, so this polls only as a safety net (5 s cap)
// until `expected` are there, then gives a stray extra dump from the
// out-of-process handler one more second, so a count above `expected` shows.
static std::set<std::filesystem::path> settledDumps(
    const std::filesystem::path &dir, size_t expected) {
    for (int i = 0; i < 50 && dumpsIn(dir).size() < expected; ++i)
        ::usleep(100 * 1000);
    ::usleep(1000 * 1000);
    return dumpsIn(dir);
}

// Re-exec this test binary as a fresh process (RR_CRASH_CHILD handled in
// test_main.ipp) so the child registers Crashpad and faults/exits without the
// fork-in-a-threaded-process deadlock a plain fork() would hit. Returns the
// child's wait status. `dumpDir` is where the child puts the dump it recovers
// (its crashDumpLocation()). `crashDb` overrides the child's crash DB
// directory -- the parent has already resolved (and cached) its own.
// `dumpsFlag` is the child's --dumps argument; with nullptr it gets none.
static int runCrashChild(const std::filesystem::path &dumpDir,
                         const char *mode, const char *crashDb = nullptr,
                         const char *dumpsFlag = "--dumps") {
    auto exe = _ts(app::execPath());
    // Resolve the handler here (parent) and hand it to the child explicitly: a
    // re-exec'd child can compute an empty execDir(), so it can't self-locate the
    // handler sitting next to the binary. Honor a caller-provided override (CI,
    // relocated installs); otherwise use the handler next to the binary.
    const char *handlerEnv = ::getenv("RR_CRASHPAD_HANDLER");
    auto handler = (handlerEnv && *handlerEnv)
                       ? std::string(handlerEnv)
                       : _ts(app::execDir() / "crashpad_handler");
    const std::string dumpDirStr = dumpDir.string();

    pid_t pid = ::fork();
    REQUIRE(pid >= 0);
    if (pid == 0) {
        ::setenv("RR_CRASH_CHILD", mode, 1);
        ::setenv("RR_CRASHPAD_HANDLER", handler.c_str(), 1);
        ::setenv("RR_CRASH_DUMP_DIR", dumpDirStr.c_str(), 1);
        if (crashDb) ::setenv("RR_CRASHDB_DIR", crashDb, 1);
        char *const argv[] = {const_cast<char *>(exe.c_str()),
                              const_cast<char *>(dumpsFlag), nullptr};
        ::execv(exe.c_str(), argv);
        ::_exit(127);  // exec failed
    }

    // Poll with a timeout so a wedged handler can never hang the suite.
    int status{};
    for (int i = 0; i < 200; ++i) {
        if (::waitpid(pid, &status, WNOHANG) == pid) return status;
        ::usleep(100 * 1000);  // 100ms * 200 = 20s cap
    }
    ::kill(pid, SIGKILL);
    ::waitpid(pid, &status, 0);
    FAIL("crash child did not exit within timeout");
    return status;
}

// Crashpad's handler is out-of-process, so a crash must be observed from a
// separate process. crashpad_handler is copied next to the test binary by
// CMake; RR_CRASHPAD_HANDLER can override. Skips if neither is present.
TEST_CASE("crashpad") {
    auto handler = app::execDir() / "crashpad_handler";
    if (!plat::env("RR_CRASHPAD_HANDLER") && !file::exists(handler)) {
        WARN("crashpad_handler not found next to test binary; skipping");
        return;
    }

    // Everything a section writes -- the dumps its children recover and their
    // crash DBs -- lives under a directory of this process's own, made afresh
    // for each section. The children's default dump directory, the system
    // temp dir, is shared: infra_tests's crash tests run beside core_tests in CI and
    // write their own dumps there, and remove them again, so counting dumps
    // there miscounted whenever the two overlapped.
    const auto root = std::filesystem::temp_directory_path()
                      / ("rr-crashpad-test-" + std::to_string(::getpid()));
    const auto crashDir = root / "dumps";
    std::error_code rootEc;
    std::filesystem::remove_all(root, rootEc);
    std::filesystem::create_directories(crashDir, rootEc);
    REQUIRE(!rootEc);
    util::Guard removeRoot = [&] {
        std::error_code ec;
        std::filesystem::remove_all(root, ec);
    };

    SECTION("crash writes a recoverable dump") {
        int status = runCrashChild(crashDir, "crash");
        REQUIRE(WIFSIGNALED(status));

        // The child relocates its own dump at crash time; no parent sweep.
        REQUIRE(settledDumps(crashDir, 1).size() == 1);
    }

    // Dumps are opt-in: without the flag, or with it set false, the crash is
    // still fatal, but no handler starts, so there is no crash DB and no dump.
    SECTION("without --dumps a crash writes no dump") {
        for (const char *flag : {(const char *)nullptr, "--dumps=false"}) {
            INFO((flag ? flag : "no --dumps"));
            auto dir = root / "crashdb-off";
            std::error_code ec;
            std::filesystem::remove_all(dir, ec);

            int status = runCrashChild(crashDir, "crash", dir.c_str(), flag);
            REQUIRE(WIFSIGNALED(status));

            // Waits a second to let any stray dump land
            REQUIRE(settledDumps(crashDir, 0).empty());
            REQUIRE(!std::filesystem::exists(dir, ec));
        }
    }

    // On macOS the child dumps via SimulateCrash() and must then stop Crashpad
    // dumping again on EXC_CRASH; on Linux Crashpad dumps once by design.
    SECTION("a crash is reported exactly once") {
        auto dir = root / "crashdb-once";

        int status = runCrashChild(crashDir, "crash", dir.c_str());
        REQUIRE(WIFSIGNALED(status));

        // Gives a stray second dump from the out-of-process handler time to land
        REQUIRE(settledDumps(crashDir, 1).size() == 1);
        REQUIRE(dumpsIn(dir / "pending").empty());
        REQUIRE(dumpsIn(dir / "completed").empty());
    }

    // A fork without exec inherits the reporter's pipes and handlers but not
    // its thread: the forked copy's crash must not consume this process's
    // crash-time report, nor be reported as this process's dump.
    SECTION("a forked child's crash does not take the parent's report") {
        auto dir = root / "crashdb-fork";

        int status = runCrashChild(crashDir, "forkcrash", dir.c_str());
        REQUIRE(WIFSIGNALED(status));

        REQUIRE(settledDumps(crashDir, 1).size() == 1);
    }

    SECTION("clean exit writes no dump") {
        auto dir = root / "crashdb-clean";

        int status = runCrashChild(crashDir, "clean", dir.c_str());
        REQUIRE(WIFEXITED(status));

        REQUIRE(dumpsIn(dir / "pending").empty());
        REQUIRE(dumpsIn(dir / "completed").empty());
        REQUIRE(dumpsIn(crashDir).empty());
    }

    // The crash DB sits in world-writable temp, so anything the engine does not
    // privately own is refused rather than used.
    SECTION("a crash DB dir that is a symlink is rejected") {
        auto link = root / "crashdb-link";
        auto target = root / "crashdb-tgt";
        std::error_code ec;
        std::filesystem::create_directories(target, ec);
        std::filesystem::create_directory_symlink(target, link, ec);
        REQUIRE(!ec);

        // Bind the status first: macOS's WIFSIGNALED takes the address of its argument.
        int status = runCrashChild(crashDir, "crash", link.c_str());
        REQUIRE(WIFSIGNALED(status));

        REQUIRE(dumpsIn(target / "pending").empty());
        REQUIRE(dumpsIn(target / "completed").empty());
    }

    SECTION("a world-writable crash DB dir is rejected") {
        auto dir = root / "crashdb-open";
        std::error_code ec;
        std::filesystem::create_directories(dir, ec);
        REQUIRE(::chmod(dir.c_str(), 0777) == 0);

        int status = runCrashChild(crashDir, "crash", dir.c_str());
        REQUIRE(WIFSIGNALED(status));

        REQUIRE(dumpsIn(dir / "pending").empty());
        REQUIRE(dumpsIn(dir / "completed").empty());
    }

    SECTION("a fresh crash DB dir is created 0700 and used") {
        auto dir = root / "crashdb-ok";

        int status = runCrashChild(crashDir, "crash", dir.c_str());
        REQUIRE(WIFSIGNALED(status));

        struct ::stat st {};
        REQUIRE(::stat(dir.c_str(), &st) == 0);
        REQUIRE((st.st_mode & 0777) == 0700);

        // Uploads are disabled, so a finished report stays in pending, unless
        // the child already relocated it at crash time. The handler is
        // out-of-process and can outlive the child, so poll for it.
        bool landed = false;
        for (int i = 0; i < 50 && !landed; ++i) {
            landed = !(dumpsIn(dir / "pending").empty()
                       && dumpsIn(dir / "completed").empty())
                     || !dumpsIn(crashDir).empty();
            if (!landed) ::usleep(100 * 1000);  // 100ms * 50 = 5s cap
        }
        REQUIRE(landed);
    }
}

}  // namespace rocketride::plat
