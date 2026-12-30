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

#include <infra.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <condition_variable>
#include <cwchar>
#include <memory>
#include <mutex>
#include <random>
#include <thread>
#include <vector>

#if ROCKETRIDE_PLAT_WIN
#include <fcntl.h>  // _O_BINARY, _O_WRONLY
#include <io.h>  // _dup, _dup2, _write, _close, _get_osfhandle, _open_osfhandle
#else
#include <fcntl.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <unistd.h>
#endif

namespace rocketride::monitor {

//-----------------------------------------------------------------------------
// THE SPLITTER
//-----------------------------------------------------------------------------

void LineSplitter::feed(std::string_view in, std::string &out) noexcept {
    for (char ch : in) {
        // A line is ended by the sink only when a byte of the node's line has
        // no room left on it: a line that fills maxLine exactly and is then
        // ended by the node's own newline goes on whole, plain, and a line cut
        // here always has that byte for its next piece, never an empty last
        // piece. A '>' that starts a line, also after blanks, goes on with its
        // escape, so it needs room for both
        const bool escape = m_lineStart && ch == '>';
        if (ch != '\n' && m_line.size() + (escape ? 2 : 1) > m_maxLine)
            flush(out);

        // Ended there, the line goes on in a piece's frame, where the '>'
        // starts nothing (flush cleared the line start): no escape
        if (escape && m_lineStart) m_line.push_back('\\');

        // A line starts again after any line break; blanks keep a line start
        // open, anything else closes it
        if (ch == '\n' || ch == '\r' || ch == '\f' || ch == '\v')
            m_lineStart = true;
        else if (ch != ' ' && ch != '\t')
            m_lineStart = false;
        m_line.push_back(ch);

        // A line goes on once the node ends it. The end of a line that was cut
        // is its last piece, framed as one, so the reader joins it to the
        // pieces before it
        if (ch == '\n') {
            if (m_cut) out += LastPieceTag;
            out += m_line;
            m_line.clear();
            m_cut = false;
        }
    }
}

void LineSplitter::flush(std::string &out) noexcept {
    if (m_line.empty()) return;

    // The held line goes out as a piece in its frame, ended with a newline of
    // the sink's own: the reader can tell this end from the node's
    out += PieceTag;
    out += m_line;
    out.push_back('\n');
    m_line.clear();

    // What the node writes next goes on the same line, as its next piece: it
    // is framed too, so no '>' at its start is a line start
    m_cut = true;
    m_lineStart = false;
}

namespace sink {
namespace {

//-----------------------------------------------------------------------------
// THE PLATFORM
//-----------------------------------------------------------------------------

/// A wait with no limit (Windows' INFINITE)
inline constexpr uint32_t Forever = 0xFFFFFFFF;

#if ROCKETRIDE_PLAT_WIN
const char *const NullDevice = "NUL";

/// The OS handle under a C runtime descriptor
HANDLE osHandle(int fd) noexcept {
    return reinterpret_cast<HANDLE>(::_get_osfhandle(fd));
}

/// Whether child processes inherit a descriptor's handle
bool setInherit(int fd, bool inherit) noexcept {
    return ::SetHandleInformation(osHandle(fd), HANDLE_FLAG_INHERIT,
                                  inherit ? HANDLE_FLAG_INHERIT : 0) != 0;
}

/// A copy of fd that no child process inherits, in fd's own mode
int privateCopy(int fd) noexcept {
    const int copy = ::_dup(fd);
    if (copy < 0) return -1;
    if (!setInherit(copy, false)) {
        ::_close(copy);
        return -1;
    }
    return copy;
}

/// A binary-mode copy of fd that no child process inherits: the sink
/// writes the bytes it read, exactly
int rawCopy(int fd) noexcept {
    const int copy = privateCopy(fd);
    if (copy >= 0) ::_setmode(copy, _O_BINARY);
    return copy;
}

/// Put src on target (1 or 2): inherited by children, and the process's
/// standard handle, which a child started without its own handles gets
bool moveOnto(int src, int target) noexcept {
    if (!moveKeeping(src, target)) return false;
    if (!setInherit(target, true)) return false;
    ::SetStdHandle(target == 1 ? STD_OUTPUT_HANDLE : STD_ERROR_HANDLE,
                   osHandle(target));
    return true;
}

int closeFd(int fd) noexcept { return ::_close(fd); }

int openNull() noexcept { return ::_open(NullDevice, _O_WRONLY | _O_BINARY); }

/// The read end of one stream's pipe. An OVERLAPPED named pipe: the reader
/// waits on its read's event, for ever while nothing is held (no wake-ups
/// on an idle engine), and drain looks at the pipe from another thread
/// without waiting on the read (a synchronous handle serializes its I/O, so
/// a peek would wait for a blocked read to finish)
class PipeReader {
public:
    /// Make the pipe; writeFd receives the write end, a C runtime descriptor
    bool open(int &writeFd) noexcept {
        // Step 1: the server end, under a name nobody can guess, one instance
        std::random_device random;
        wchar_t name[128];
        ::swprintf(
            name, 128, L"\\\\.\\pipe\\rocketride-sink-%lu-%08x%08x%08x%08x",
            ::GetCurrentProcessId(), random(), random(), random(), random());
        m_read = ::CreateNamedPipeW(name,
                                    PIPE_ACCESS_INBOUND | FILE_FLAG_OVERLAPPED |
                                        FILE_FLAG_FIRST_PIPE_INSTANCE,
                                    PIPE_TYPE_BYTE | PIPE_READMODE_BYTE |
                                        PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
                                    1, 64 * 1024, 64 * 1024, 0, nullptr);
        if (m_read == INVALID_HANDLE_VALUE) return false;

        // Step 2: the write end; it must be this process's: a pipe's name
        // can be listed, and another process could have connected first
        HANDLE write = ::CreateFileW(name, GENERIC_WRITE, 0, nullptr,
                                     OPEN_EXISTING, 0, nullptr);
        ULONG client = 0;
        if (write == INVALID_HANDLE_VALUE ||
            !::GetNamedPipeClientProcessId(m_read, &client) ||
            client != ::GetCurrentProcessId()) {
            if (write != INVALID_HANDLE_VALUE) ::CloseHandle(write);
            close();
            return false;
        }

        // Step 3: the read's event, and the write end as a descriptor
        m_event = ::CreateEventW(nullptr, TRUE, FALSE, nullptr);
        writeFd = ::_open_osfhandle(reinterpret_cast<intptr_t>(write),
                                    _O_WRONLY | _O_BINARY);
        if (!m_event || writeFd < 0) {
            if (writeFd < 0) ::CloseHandle(write);
            close();
            return false;
        }
        return true;
    }

    /// Read up to size bytes into buf, waiting at most timeoutMs (Forever
    /// for no limit): the bytes read, 0 at the end. timedOut is set when
    /// nothing came in time; the read stays issued into buf, which the
    /// caller leaves alone until a later call returns. busy is set when the
    /// read has completed, before its bytes are handed on; until then
    /// empty() counts the completed read as waiting (its event stays set),
    /// so drain never sees the bytes nowhere
    long read(char *buf, size_t size, uint32_t timeoutMs, bool &timedOut,
              std::atomic<bool> &busy) noexcept {
        timedOut = false;
        for (;;) {
            if (!m_inFlight) {
                ::ResetEvent(m_event);
                m_overlapped = {};
                m_overlapped.hEvent = m_event;
                if (!::ReadFile(m_read, buf, static_cast<DWORD>(size), nullptr,
                                &m_overlapped) &&
                    ::GetLastError() != ERROR_IO_PENDING)
                    return 0;
                m_inFlight = true;
            }
            if (::WaitForSingleObject(m_event, timeoutMs) == WAIT_TIMEOUT) {
                timedOut = true;
                return -1;
            }
            m_inFlight = false;
            busy = true;
            DWORD got = 0;
            if (!::GetOverlappedResult(m_read, &m_overlapped, &got, FALSE))
                return 0;
            if (got > 0) return static_cast<long>(got);
            busy = false;
        }
    }

    /// Nothing waits to be read: the pipe is empty and no read has
    /// completed that the reader has not taken yet
    bool empty() const noexcept {
        DWORD avail = 0;
        if (!::PeekNamedPipe(m_read, nullptr, 0, nullptr, &avail, nullptr))
            return true;
        return avail == 0 && ::WaitForSingleObject(m_event, 0) != WAIT_OBJECT_0;
    }

    /// Let go of the read end
    void close() noexcept {
        if (m_read != INVALID_HANDLE_VALUE) ::CloseHandle(m_read);
        if (m_event) ::CloseHandle(m_event);
        m_read = INVALID_HANDLE_VALUE;
        m_event = nullptr;
    }

private:
    HANDLE m_read = INVALID_HANDLE_VALUE;
    HANDLE m_event = nullptr;
    OVERLAPPED m_overlapped{};
    bool m_inFlight = false;
};

long writeSome(int fd, const char *buf, size_t size) noexcept {
    return ::_write(fd, buf, static_cast<unsigned>(size));
}
#else
const char *const NullDevice = "/dev/null";

/// A copy of fd that no child process inherits
int privateCopy(int fd) noexcept { return ::fcntl(fd, F_DUPFD_CLOEXEC, 3); }

/// The same: POSIX descriptors have no text mode
int rawCopy(int fd) noexcept { return privateCopy(fd); }

/// Put src on target (1 or 2); dup2 clears close-on-exec, so children inherit
/// it
bool moveOnto(int src, int target) noexcept {
    return ::dup2(src, target) == target;
}

int closeFd(int fd) noexcept { return ::close(fd); }

int openNull() noexcept { return ::open(NullDevice, O_WRONLY | O_CLOEXEC); }

/// The read end of one stream's pipe: the reader waits in poll, for ever
/// while nothing is held
class PipeReader {
public:
    /// Make the pipe, both ends closed on exec until the write end is
    /// moved onto 1 or 2; writeFd receives the write end
    bool open(int &writeFd) noexcept {
        int fds[2];
        if (::pipe(fds) != 0) return false;
        ::fcntl(fds[0], F_SETFD, FD_CLOEXEC);
        ::fcntl(fds[1], F_SETFD, FD_CLOEXEC);
        m_read = fds[0];
        writeFd = fds[1];
        return true;
    }

    /// Read up to size bytes, waiting at most timeoutMs (Forever for no
    /// limit): the bytes read, 0 at the end; timedOut set when nothing came.
    /// busy is set once bytes are there and BEFORE they are taken out of the
    /// pipe: drain, which looks at the pipe and then at busy, never sees
    /// both empty while bytes are on their way to the reader
    long read(char *buf, size_t size, uint32_t timeoutMs, bool &timedOut,
              std::atomic<bool> &busy) noexcept {
        timedOut = false;
        pollfd p{m_read, POLLIN, 0};
        const int wait =
            timeoutMs == Forever ? -1 : static_cast<int>(timeoutMs);
        for (;;) {
            const int n = ::poll(&p, 1, wait);
            if (n < 0 && errno == EINTR) continue;
            if (n == 0) {
                timedOut = true;
                return -1;
            }
            break;
        }
        busy = true;
        for (;;) {
            const auto n = ::read(m_read, buf, size);
            if (n < 0 && errno == EINTR) continue;
            return n > 0 ? static_cast<long>(n) : 0;
        }
    }

    /// Nothing waits in the pipe
    bool empty() const noexcept {
        int avail = 0;
        return ::ioctl(m_read, FIONREAD, &avail) != 0 || avail <= 0;
    }

    /// Let go of the read end
    void close() noexcept {
        if (m_read >= 0) ::close(m_read);
        m_read = -1;
    }

private:
    int m_read = -1;
};

long writeSome(int fd, const char *buf, size_t size) noexcept {
    for (;;) {
        const auto n = ::write(fd, buf, size);
        if (n < 0 && errno == EINTR) continue;
        return static_cast<long>(n);
    }
}
#endif

/// Write every byte, or stop at the first failure (the reader is gone);
/// progress, when given, counts the bytes as they go, and most caps one
/// write: a blocking write to a pipe returns only once all it was given is
/// taken, so progress moves once per write
void writeAll(int fd, const std::string &data,
              std::atomic<uint64_t> *progress = nullptr,
              size_t most = SIZE_MAX) noexcept {
    size_t done = 0;
    while (done < data.size()) {
        const auto n = writeSome(fd, data.data() + done,
                                 std::min(most, data.size() - done));
        if (n <= 0) return;
        done += static_cast<size_t>(n);
        if (progress) *progress += static_cast<uint64_t>(n);
    }
}

/// The process's exit has begun: exitBegun() was called, or a
/// global cancel (the server's stop) is under way
std::atomic<bool> g_exitBegun{false};
bool exiting() noexcept {
    return g_exitBegun.load() || rocketride::async::cancelled(true);
}

//-----------------------------------------------------------------------------
/// @details
///		The real stderr, written on a thread of its own. The
///		reader hands each batch over and waits for it: for ever while the
///		process runs, so a real stderr read slowly holds the node back as
///		it did before the sink (back-pressure, nothing lost); once the exit
///		has begun, only while the write makes progress. A real stderr that
///		takes nothing for StallMs then is stalled: the batch is left with
///		the writer, and every batch after it is dropped until the writer
///		gets that batch out, so the reader keeps emptying fd 2's pipe. A
///		blocked write on the reader's own thread
///		could not be given up on (a write in progress cannot be interrupted
///		without a signal on POSIX, nor without another thread on Windows),
///		and making the real stream non-blocking would change it for every
///		process sharing it (a terminal, the parent's pipe)
//-----------------------------------------------------------------------------
class Forwarder {
public:
    /// Start the writer for the real stream fd; false if it could not be
    /// started, and every batch is then written on the reader's thread
    bool start(int fd) noexcept {
        m_fd = fd;
        try {
            std::thread([this] { run(); }).detach();
            m_started = true;
        } catch (...) {
            m_started = false;
        }
        return m_started;
    }

    /// What became of a batch handed to write()
    enum class Wrote {
        /// Written out whole
        Out,
        /// The stream stalled on it: it is left with the writer, which may
        /// still get it out
        Kept,
        /// The stream had stalled already: dropped, never written
        Dropped,
    };

    /// Write data on (it is taken; data is left empty)
    Wrote write(std::string &data) noexcept {
        if (!m_started) {
            writeAll(m_fd, data);
            data.clear();
            return Wrote::Out;
        }
        std::unique_lock lock(m_lock);
        if (m_stalled) {
            data.clear();
            return Wrote::Dropped;
        }
        m_job.swap(data);
        data.clear();
        m_pending = true;
        m_wake.notify_one();

        // Waited on in slices, so an exit that begins during a long write is
        // noticed: before it, no limit; after it, StallMs with no progress
        auto seen = m_progress.load();
        auto since = std::chrono::steady_clock::now();
        while (m_pending) {
            m_done.wait_for(lock, std::chrono::milliseconds(50));
            if (!m_pending) break;
            const auto now = std::chrono::steady_clock::now();
            const auto progress = m_progress.load();
            if (!exiting() || progress != seen) {
                seen = progress;
                since = now;
                continue;
            }
            if (now - since >= std::chrono::milliseconds(StallMs)) {
                m_stalled = true;
                return Wrote::Kept;
            }
        }
        return Wrote::Out;
    }

private:
    /// The writer: one batch at a time, each written whole unless the
    /// real stream fails. Written ChunkBytes at a time, so the progress the
    /// stall rule reads moves with every few KiB a slow reader takes, not
    /// once per batch: a reader that takes a 128 KiB batch in more than
    /// StallMs, but keeps taking, is never declared stalled.
    /// A batch that finishes ends a stall: the real stream takes bytes
    /// again, so the batches after it go out rather than being dropped
    void run() noexcept {
        std::unique_lock lock(m_lock);
        for (;;) {
            m_wake.wait(lock, [this] { return m_pending; });
            std::string job;
            job.swap(m_job);
            lock.unlock();
            writeAll(m_fd, job, &m_progress, ChunkBytes);
            lock.lock();
            m_pending = false;
            m_stalled = false;
            m_done.notify_all();
        }
    }

    /// The most one write to the real stream is given; PIPE_BUF on Linux,
    /// so a chunk is never torn by another writer of the same pipe
    static constexpr size_t ChunkBytes = 4096;

    int m_fd = -1;
    bool m_started = false;
    std::mutex m_lock;
    std::condition_variable m_wake;
    std::condition_variable m_done;
    std::string m_job;
    bool m_pending = false;
    bool m_stalled = false;
    std::atomic<uint64_t> m_progress{0};
};

//-----------------------------------------------------------------------------
// THE STREAMS
//-----------------------------------------------------------------------------

/// One stream the sink stands in front of
struct Stream {
    /// The descriptor node code writes to: 1 or 2
    int target = -1;
    /// The read end of the pipe now on target
    PipeReader reader;
    /// The real stream, written as raw bytes
    int realFd = -1;
    /// Written under the log's console lock: stdout, which carries the frames
    bool underLock = false;
    /// Between a read and the write of what it completed
    std::atomic<bool> busy{false};
    /// An unfinished line is held
    std::atomic<bool> pending{false};
    /// Writes the real stream for a stream not under the lock (stderr)
    Forwarder forwarder;
    /// Bytes dropped once the real stream stalled after the exit began
    std::atomic<uint64_t> dropped{0};
    /// The stall has been warned of (once)
    std::atomic<bool> stallWarned{false};
};

/// The two streams, made once and never destroyed. Their readers and the
/// stderr writer are detached threads that live until the process ends, the
/// writer waiting on its condition variable whenever it is idle; as statics,
/// the exit's destructors ran ~condition_variable under that waiter, and on
/// glibc 2.25 and later pthread_cond_destroy waits for every waiter to leave,
/// so every clean Linux exit hung there after its exit frame. Not stopped and
/// joined before the destructors instead: the writer may be inside a write
/// to a real stderr nobody reads, which no join can bound
Stream (&g_streams)[2] = *new Stream[1][2];
std::atomic<bool> g_installed{false};
std::atomic<bool> g_stopped{false};
std::atomic<bool> g_uninstalled{false};
std::atomic<FILE *> g_protocolOut{nullptr};

/// For the tests (testing::setForwardHook): run before each batch goes out
std::atomic<void (*)()> g_forwardHook{nullptr};

/// Write the lines a read completed on to the real stream
void forward(Stream &stream, std::string &out) noexcept {
    if (out.empty()) return;
    if (const auto hook = g_forwardHook.load()) hook();
    // Once stopped, nothing more goes out, and no lock is taken: the
    // process is ending. On stdout the stop is checked again under the
    // console lock, which close() takes to stop: a batch never lands after
    // the exit frame, whatever paused this thread between the two checks
    if (!g_stopped.load()) {
        if (stream.underLock) {
            auto guard = rocketride::log::consoleLock();
            if (!g_stopped.load()) writeAll(stream.realFd, out);
        } else {
            // stderr: through its writer, which gives up only once the exit
            // has begun and the real stream takes nothing for StallMs (R352
            // item 9); from then on the batches are dropped and counted. The
            // batch it stalled on is left with the writer, which may still
            // get it out, so it is not counted (review of #3750). The stall
            // is warned of once, under the console lock close() stops under
            // (recursive, as the log takes it too), with the stop looked at
            // again: a write that stalled across close() logs nothing after
            // the exit frame
            const auto size = out.size();
            const auto wrote = stream.forwarder.write(out);
            if (wrote == Forwarder::Wrote::Dropped)
                stream.dropped.fetch_add(size);
            if (wrote != Forwarder::Wrote::Out &&
                !stream.stallWarned.exchange(true)) {
                auto guard = rocketride::log::consoleLock();
                if (!g_stopped.load())
                    LOG(Always, "Warning: the real stderr took nothing for",
                        StallMs,
                        "ms after the exit began; what is written to stderr "
                        "is dropped from now on, so the exit is not held on "
                        "it");
            }
        }
    }
    out.clear();
}

/// The reader of one stream, until its pipe ends
void readLoop(Stream &stream) noexcept {
    LineSplitter splitter{MaxLine};
    std::string out;
    std::vector<char> buf(64 * 1024);
    // When the unfinished line held now started: its PartialMs run from
    // there, not from the last bytes, so a slow drip is ended in time
    auto lineStarted = std::chrono::steady_clock::now();
    for (;;) {
        // Step 1: wait for bytes, for ever while nothing is held; an
        // unfinished line waits for its end PartialMs at most, then is ended
        // by the sink, so a frame written after it starts a line
        uint32_t waitMs = Forever;
        bool expired = false;
        if (splitter.pending()) {
            const auto held =
                std::chrono::duration_cast<std::chrono::milliseconds>(
                    std::chrono::steady_clock::now() - lineStarted)
                    .count();
            // Past its deadline the line is ended now, before any more bytes
            // are read: a pipe that stays readable would otherwise keep it
            // held until MaxLine
            expired = held >= PartialMs;
            waitMs = expired ? 0 : PartialMs - uint32_t(held);
        }
        bool timedOut = false;
        const auto n = expired
                           ? 0
                           : stream.reader.read(buf.data(), buf.size(), waitMs,
                                                timedOut, stream.busy);
        if (expired || timedOut) {
            stream.busy = true;
            splitter.flush(out);
            stream.pending = false;
            forward(stream, out);
            stream.busy = false;
            continue;
        }
        if (n <= 0) break;

        // Step 2: what came, cut into lines and written on. An unfinished
        // line that starts with these bytes (none was held, or a held one
        // ended in them) starts its PartialMs now
        stream.busy = true;
        const bool wasHeld = splitter.pending();
        splitter.feed({buf.data(), static_cast<size_t>(n)}, out);
        if (splitter.pending() && (!wasHeld || !out.empty()))
            lineStarted = std::chrono::steady_clock::now();
        stream.pending = splitter.pending();
        const bool wrote = !out.empty();
        forward(stream, out);
        // The time the batch took to go out is not the held line's: a real
        // stream read slowly holds this thread in forward() (back-pressure),
        // and the line's PartialMs counted across it would end a line whose
        // rest is already waiting in the pipe. Its PartialMs start again once
        // the batch is out, so a line held while output is blocked is
        // delivered whole
        if (wrote && splitter.pending())
            lineStarted = std::chrono::steady_clock::now();
        stream.busy = false;
    }

    // Every writer is gone: the held line goes on
    splitter.flush(out);
    stream.pending = false;
    forward(stream, out);
    stream.busy = false;
}

/// Close each descriptor that was made
void closeAll(std::initializer_list<int> fds) noexcept {
    for (int fd : fds)
        if (fd >= 0) closeFd(fd);
}

}  // namespace

#if ROCKETRIDE_PLAT_WIN
bool moveKeeping(int src, int target) noexcept {
    // Step 1: the handle under target is protected from the close _dup2
    // makes. Not under a debugger: there a close of a protected handle
    // raises STATUS_HANDLE_NOT_CLOSABLE in the closing thread, so the move
    // closes the handle as the C runtime does
    const HANDLE before = osHandle(target);
    const bool keep =
        !::IsDebuggerPresent() &&
        ::SetHandleInformation(before, HANDLE_FLAG_PROTECT_FROM_CLOSE,
                               HANDLE_FLAG_PROTECT_FROM_CLOSE) != 0;

    // Step 2: the move; the C runtime frees target's slot even though the
    // close failed, then gives target a copy of src's handle
    const bool moved = ::_dup2(src, target) == 0;

    // Step 3: the kept handle is closable again, and no longer passed to
    // children, as the copy the sink writes through is not. If the move
    // failed it is still target's, so only the protection goes
    if (keep)
        ::SetHandleInformation(
            before,
            moved ? HANDLE_FLAG_PROTECT_FROM_CLOSE | HANDLE_FLAG_INHERIT
                  : HANDLE_FLAG_PROTECT_FROM_CLOSE,
            0);
    return moved;
}
#endif

//-----------------------------------------------------------------------------
// THE SINK
//-----------------------------------------------------------------------------

Error install() noexcept {
    if (g_installed.load()) return {};

    // Step 1: what the C runtime still holds for 1 and 2 goes out first
    std::fflush(stdout);
    std::fflush(stderr);

    // Step 2: everything made before anything moves, so a failure leaves the
    // streams as they were: a private copy of each real stream, the raw copy
    // the sink writes through, and a pipe for each
    const int targets[2] = {1, 2};
    int real = privateCopy(1);
    int raw[2] = {-1, -1};
    int writes[2] = {-1, -1};
    const auto unmake = [&]() noexcept {
        closeAll({real, raw[0], raw[1], writes[0], writes[1]});
        for (auto &stream : g_streams) stream.reader.close();
    };
    for (int i = 0; i < 2; i++) {
        raw[i] = rawCopy(targets[i]);
        if (real < 0 || raw[i] < 0 || !g_streams[i].reader.open(writes[i])) {
            const auto ccode =
                APERR(errno, "The output sink could not be made", targets[i]);
            unmake();
            return ccode;
        }
    }

    // Step 3: open a private FILE* on the real stdout for monitor protocol
    // frames (App::outputTag), so frames always reach the parent server even
    // when --log.file redirects normal logs to a file (R14-C02-08-b1). When
    // the log stream itself is stdout, point options().logFile at it too.
#if ROCKETRIDE_PLAT_WIN
    FILE *protocolOut = ::_fdopen(real, "w");
#else
    FILE *protocolOut = ::fdopen(real, "w");
#endif
    if (!protocolOut) {
        const auto ccode =
            APERR(errno, "The output sink could not open the real stdout");
        unmake();
        return ccode;
    }

    // Step 4: 1 and 2 onto the pipes, under the console lock so no log line
    // is half written while its stream moves
    int failed = 0;
    {
        auto guard = rocketride::log::consoleLock();
        for (int i = 0; i < 2 && !failed; i++) {
            if (!moveOnto(writes[i], targets[i])) failed = targets[i];
            closeFd(writes[i]);
        }
        if (rocketride::log::options().logFile == stdout)
            rocketride::log::options().logFile = protocolOut;
        g_protocolOut.store(protocolOut, std::memory_order_release);
    }
    if (failed) {
        // The streams may be half moved: an engine that cannot keep node
        // output off its frames does not run (outside the lock, which the
        // fatality's own log line takes)
        dev::fatality(_location, "The output sink could not take over", failed,
                      errno);
    }

    // Step 5: a reader per stream, for the life of the process
    for (int i = 0; i < 2; i++) {
        auto &stream = g_streams[i];
        stream.target = targets[i];
        stream.realFd = raw[i];
        stream.underLock = targets[i] == 1;
        if (!stream.underLock) stream.forwarder.start(stream.realFd);
        std::thread([&stream] { readLoop(stream); }).detach();
    }
    g_installed = true;
    return {};
}

void drain(uint32_t boundMs) noexcept {
    if (!g_installed.load() || g_stopped.load()) return;

    // Done once both streams are seen idle twice in a row: nothing waiting
    // in a pipe (or in a read the reader has not taken), no read being
    // written on, no unfinished line held (the reader ends one within
    // PartialMs). The Windows read end is overlapped, so looking at it never
    // waits on the reader's read
    const auto until =
        std::chrono::steady_clock::now() + std::chrono::milliseconds(boundMs);
    int quiet = 0;
    while (std::chrono::steady_clock::now() < until) {
        bool idle = true;
        for (auto &stream : g_streams)
            if (!stream.reader.empty() || stream.busy.load() ||
                stream.pending.load())
                idle = false;
        if (!idle)
            quiet = 0;
        else if (++quiet == 2)
            return;
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
}

void close() noexcept {
    if (!g_installed.load()) return;

    // Under the console lock, which the stdout reader holds for each write
    // and checks the stop under: once this returns, no node output reaches
    // stdout, and the exit frame written next is the last line
    auto guard = rocketride::log::consoleLock();
    g_stopped = true;
}

void settle(uint32_t boundMs) noexcept {
    if (!g_installed.load() || g_stopped.load()) return;
    const auto until =
        std::chrono::steady_clock::now() + std::chrono::milliseconds(boundMs);

    // Step 1: what the C runtime holds goes into the pipes, flushed on a
    // thread of its own and waited for until the deadline: a flush
    // into a pipe whose reader is stuck writing to a stream nobody reads
    // blocks, and it is left blocked there rather than holding the exit.
    // The log writes its frames through its own stream, never these
    auto flushed = std::make_shared<std::atomic<bool>>(false);
    try {
        std::thread([flushed] {
            std::fflush(stdout);
            std::fflush(stderr);
            *flushed = true;
        }).detach();
    } catch (...) {
        *flushed = true;
    }
    while (!flushed->load() && std::chrono::steady_clock::now() < until)
        std::this_thread::sleep_for(std::chrono::milliseconds(1));

    // Step 2: everything in the pipes goes on, in what is left of the time
    const auto left = std::chrono::duration_cast<std::chrono::milliseconds>(
                          until - std::chrono::steady_clock::now())
                          .count();
    if (left > 0) drain(static_cast<uint32_t>(left));

    // Step 3: what was dropped while the real stderr stalled is said before
    // the exit frame, on the log's stream. Bounded by the same deadline on a
    // detached thread so a stalled stdout forwarder holding consoleLock cannot
    // push settle() past boundMs.
    if (const auto dropped = g_streams[1].dropped.load()) {
        if (std::chrono::steady_clock::now() < until) {
            auto logged = std::make_shared<std::atomic<bool>>(false);
            try {
                std::thread([dropped, logged] {
                    auto guard = rocketride::log::consoleLock();
                    if (!g_stopped.load())
                        LOG(Always, "Warning: the output sink dropped", dropped,
                            "bytes written to stderr after the real stderr "
                            "stalled");
                    logged->store(true, std::memory_order_release);
                }).detach();
            } catch (...) {
                logged->store(true, std::memory_order_release);
            }
            while (!logged->load(std::memory_order_acquire) &&
                   std::chrono::steady_clock::now() < until)
                std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
    }
}

void exitBegun() noexcept { g_exitBegun = true; }

void uninstall() noexcept {
    if (!g_installed.load() || g_uninstalled.exchange(true)) return;

    // Step 1: the readers write nothing more (close() stopped them already
    // when an exit frame was written). No drain here: this runs after the
    // exit frame, and the server gives a process a bounded time from that
    // frame to its exit (an exit line from a process still running after it
    // is refused), so nothing of the sink may add to it. Output written
    // this late is lost, as a process killed after its exit line loses it
    g_stopped = true;

    // Step 2: 1 and 2 go to the null device, so a late writer never waits
    // on a pipe. Nothing is flushed here: it could only reach the
    // null device, and a flush takes the stream's lock, which a writer
    // blocked on a full pipe may hold for as long as it stays blocked
    const int null = openNull();
    if (null < 0) return;
    for (int target : {1, 2}) moveOnto(null, target);
    closeFd(null);
}

bool installed() noexcept { return g_installed.load(); }

FILE *protocolStream() noexcept {
    return g_protocolOut.load(std::memory_order_acquire);
}

namespace testing {

void setForwardHook(void (*hook)()) noexcept { g_forwardHook.store(hook); }

int startReader(int realFd) noexcept {
    // Never destroyed, as the sink's own streams are not: its reader and
    // writer are detached threads that may outlive the test
    auto *stream = new Stream;
    stream->realFd = realFd;
    int writeFd = -1;
    if (!stream->reader.open(writeFd)) {
        delete stream;  // no thread was started on it
        return -1;
    }
    stream->forwarder.start(realFd);
    try {
        std::thread([stream] { readLoop(*stream); }).detach();
    } catch (...) {
        closeFd(writeFd);
        return -1;
    }
    return writeFd;
}

}  // namespace testing

}  // namespace sink
}  // namespace rocketride::monitor
