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
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <time.h>
#include <unistd.h>

#include <atomic>

namespace ap::application::signal {

namespace {

static_assert(std::atomic<bool>::is_always_lock_free,
              "signalHandler requires lock-free std::atomic<bool>");
static_assert(std::atomic<int>::is_always_lock_free,
              "signalHandler requires lock-free std::atomic<int>");

// Self-pipe carrying caught signal numbers from signalHandler() to listener()
// (0 is the shutdown sentinel written by deinit()). Kept open for process
// lifetime once created in init() so an in-flight signalHandler() never races
// with deinit() closing or reusing the fds.
int g_sigPipe[2]{-1, -1};

// PID that started g_listener; a forked child has no listener thread.
pid_t g_listenerPid{};

// First fatal signal number recorded by signalHandler(), or 0 if none.
// Held outside the nonblocking self-pipe so a full pipe cannot drop it.
std::atomic<int> g_fatalSignal{0};

// Set by listener() once drainOutputForCrash() and signal logging finish and
// dev::fatality() is about to run, so signalHandler() can allow slow backtrace
// symbolization (e.g. under ASan) or Crashpad minidump capture to complete.
std::atomic<bool> g_fatalInProgress{false};

// Listener thread context
std::optional<async::Thread> g_listener;

// List of signals to intercept not including every single one of them
_const std::array SigList = {
    // Termination request signal
    SIGTERM,

    // Critical signals
    SIGFPE, SIGILL, SIGSEGV, SIGBUS, SIGABRT,

    // Non critical signals
    SIGINT, SIGQUIT, SIGHUP};

bool isFatalSignal(int sig) noexcept {
    switch (sig) {
        case SIGFPE:
        case SIGILL:
        case SIGSEGV:
        case SIGBUS:
        case SIGABRT:
            return true;
        default:
            return false;
    }
}

bool makePipe(int (&fds)[2], bool nonBlockWrite) noexcept {
    if (::pipe(fds) != 0) return false;
    ::fcntl(fds[0], F_SETFD, FD_CLOEXEC);
    ::fcntl(fds[1], F_SETFD, FD_CLOEXEC);
    if (nonBlockWrite) {
        const int flags = ::fcntl(fds[1], F_GETFL, 0);
        if (flags >= 0) ::fcntl(fds[1], F_SETFL, flags | O_NONBLOCK);
    }
    return true;
}

void closePipe(int (&fds)[2]) noexcept {
    for (int &fd : fds) {
        if (fd >= 0) {
            ::close(fd);
            fd = -1;
        }
    }
}

// Async-signal-safe: restores SIG_DFL, unblocks sig on this thread, and
// re-raises it so the process terminates with that signal.
void restoreDefaultAndReraise(int sig) noexcept {
    struct sigaction dfl {};
    dfl.sa_handler = SIG_DFL;
    sigemptyset(&dfl.sa_mask);
    ::sigaction(sig, &dfl, nullptr);

    sigset_t set;
    sigemptyset(&set);
    sigaddset(&set, sig);
    ::pthread_sigmask(SIG_UNBLOCK, &set, nullptr);
    ::raise(sig);
}

// Strictly async-signal-safe: uses only getpid, lock-free atomic<bool>/<int>,
// write, clock_gettime, nanosleep, sigaction, sigemptyset, sigaddset,
// pthread_sigmask, raise, and _exit.
void signalHandler(int sig) noexcept {
    const int savedErrno = errno;

    // A forked child has no listener thread: restore default action and
    // re-raise for all intercepted signals so none are swallowed or sent to
    // the parent's pipe.
    if (::getpid() != g_listenerPid) {
        restoreDefaultAndReraise(sig);
        if (isFatalSignal(sig)) ::_exit(128 + sig);
        errno = savedErrno;
        return;
    }

    if (!isFatalSignal(sig)) {
        if (g_sigPipe[1] >= 0) {
            const unsigned char b = static_cast<unsigned char>(sig);
            while (::write(g_sigPipe[1], &b, 1) < 0 && errno == EINTR) {
            }
        }
        errno = savedErrno;
        return;
    }

    // dev::fatality() already finished reporting and called std::abort().
    if (dev::fatalityFinished().load(std::memory_order_acquire)) {
        restoreDefaultAndReraise(sig);
        ::_exit(128 + sig);
    }

    // Record only the first fatal signal outside the lossy nonblocking pipe,
    // then poke the pipe to wake listener() if it is sleeping in poll().
    int expected = 0;
    if (g_fatalSignal.compare_exchange_strong(expected, sig,
                                              std::memory_order_acq_rel,
                                              std::memory_order_acquire) &&
        g_sigPipe[1] >= 0) {
        const unsigned char b = static_cast<unsigned char>(sig);
        while (::write(g_sigPipe[1], &b, 1) < 0 && errno == EINTR) {
        }
    }

    // Hold the crashing thread so abort() does not immediately reset SIGABRT
    // to SIG_DFL and kill the process before listener() drains OutputSink and
    // emits >EXIT (and so a faulting thread does not spin re-faulting).
    // Bounded to 5 s if listener() deadlocks before entering dev::fatality(),
    // and extended to 20 s once g_fatalInProgress is set so slow Backtrace()
    // symbolization (e.g. under ASan) or Crashpad dump capture can complete.
    struct timespec start {}, now {};
    ::clock_gettime(CLOCK_MONOTONIC, &start);
    constexpr int64_t EntryWaitMs = 5000;
    constexpr int64_t FatalityWaitMs = 20000;
    for (;;) {
        if (dev::fatalityFinished().load(std::memory_order_acquire)) break;
        ::clock_gettime(CLOCK_MONOTONIC, &now);
        const int64_t elapsedMs =
            (now.tv_sec - start.tv_sec) * 1000 +
            (now.tv_nsec - start.tv_nsec) / 1'000'000;
        const int64_t limitMs =
            g_fatalInProgress.load(std::memory_order_acquire) ? FatalityWaitMs
                                                              : EntryWaitMs;
        if (elapsedMs >= limitMs) break;
        const int64_t remainingMs = limitMs - elapsedMs;
        const int64_t sliceMs = remainingMs < 10 ? remainingMs : 10;
        struct timespec req {
            0, static_cast<long>(sliceMs * 1'000'000)
        };
        ::nanosleep(&req, nullptr);
    }

    restoreDefaultAndReraise(sig);
    ::_exit(128 + sig);
}

// Setup all the signal handlers
void enableHandler() noexcept {
    // Setup sigaction object
    struct sigaction sigact {};
    sigact.sa_handler = signalHandler;
    sigact.sa_flags = 0;

    // Register handler for all signals we are intercepting
    sigemptyset(&sigact.sa_mask);
    for (auto sig : SigList) sigaddset(&sigact.sa_mask, sig);
    for (auto sig : SigList) sigaction(sig, &sigact, nullptr);
}

// De-registers the signal handler
void disableHandler() noexcept {
    for (auto sig : SigList) ::signal(sig, SIG_DFL);
}

// Signal handler for Linux.
void processSignal(int signal) noexcept {
    // For fatal signals, drain any queued node output (stderr / held partial
    // lines) before writing crash lines to the real stdout so node output
    // always precedes the crash text.
    if (isFatalSignal(signal)) dev::drainOutputForCrash();

    // Log the signal details
    const Text errorStr =
        _fmt("Application received system signal: {}: {} ({})",
             plat::renderSignal(signal), plat::renderSignalDescription(signal),
             signal);
    LOG(Always, errorStr);

    // Handle non-terminal signals
    switch (signal) {
        case SIGHUP:
            // Hups are allowed, ignore for now
            return;

        case SIGTERM:
        case SIGQUIT:
        case SIGINT:
            // Initiate global cancel, second time will force exit
            async::globalCancel();
            return;
    }

    // Finally, exit
    g_fatalInProgress.store(true, std::memory_order_release);
    dev::fatality(_location, APERR(Ec::Crash, errorStr));
}

// A thread which watches for a signal to be set, and calls the
// signal handler api so that we can do things like malloc etc.
void listener() noexcept {
    // Handlers are installed synchronously in init(); just disable on exit.
    auto guard = util::Guard{disableHandler};

    auto handlePendingFatal = []() noexcept -> bool {
        const int fatalSig = g_fatalSignal.load(std::memory_order_acquire);
        if (!fatalSig) return false;
        processSignal(fatalSig);
        return true;
    };

    while (!async::cancelled(false)) {
        if (handlePendingFatal()) break;

        pollfd p{g_sigPipe[0], POLLIN, 0};
        const int ready = ::poll(&p, 1, -1);
        if (handlePendingFatal()) break;
        if (ready < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (ready == 0) continue;

        unsigned char sig = 0;
        const ssize_t n = ::read(g_sigPipe[0], &sig, 1);
        if (handlePendingFatal()) break;
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            break;
        }
        if (sig == 0 || async::cancelled(false)) break;
        processSignal(static_cast<int>(sig));
    }
}

}  // namespace

void deinit() noexcept;

void init() noexcept {
    // Ignore SIGPIPE
    ::signal(SIGPIPE, SIG_IGN);

    ASSERTD_MSG(!g_listener, "Signals already initialized");

    const bool sigPipeOk = makePipe(g_sigPipe, true);
    ASSERTD_MSG(sigPipeOk, "Failed to create signal pipe");
    // Without the pipe no listener could ever wake: keep the default actions
    if (!sigPipeOk) return;
    g_listenerPid = ::getpid();
    g_fatalSignal.store(0, std::memory_order_relaxed);
    g_fatalInProgress.store(false, std::memory_order_relaxed);
    dev::fatalityFinished().store(false, std::memory_order_relaxed);

    // Install synchronously (not on the listener thread) so any handler layered
    // on later -- notably Crashpad in plat::init() -- reliably sits on top of
    // ours and can chain back. Doing this on the thread raced with Crashpad.
    enableHandler();

    g_listener.emplace(_location, "Signal Listener", listener);
    if (g_listener->start()) {
        ASSERTD_MSG(false, "Failed to start signal listener");
        disableHandler();
        g_listener.reset();
        closePipe(g_sigPipe);
        return;
    }

    // listener() will not quit if deinit() is not called (it may happen in some
    // cases), so lets ensure deinit() call in any case
    std::atexit(deinit);
}

void deinit() noexcept {
    // A forked child inherits atexit(deinit), g_sigPipe, and g_listener, but
    // not the listener thread: never write the shutdown sentinel to the
    // parent's pipe or touch the non-existent thread handle.
    if (::getpid() != g_listenerPid) return;
    if (!g_listener || !g_listener->running()) return;
    g_listener->cancel();
    if (g_sigPipe[1] >= 0) {
        const unsigned char stop = 0;
        while (::write(g_sigPipe[1], &stop, 1) < 0 && errno == EINTR) {
        }
    }
    g_listener->stop();
}

}  // namespace ap::application::signal
