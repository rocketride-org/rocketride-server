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

#include <engLib/eng.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <thread>
#include <vector>

#if ROCKETRIDE_PLAT_WIN
#include <fcntl.h>  // _O_BINARY, _O_NOINHERIT, _O_WRONLY
#include <io.h>     // _dup, _dup2, _pipe, _read, _write, _close, _get_osfhandle
#else
#include <fcntl.h>
#include <poll.h>
#include <unistd.h>
#endif

namespace engine::monitor {

//-----------------------------------------------------------------------------
// THE SPLITTER
//-----------------------------------------------------------------------------

void LineSplitter::feed(std::string_view in, std::string &out) noexcept {
    for (char ch : in) {
        // A '>' that starts a line, also after blanks, is escaped
        if (m_lineStart && ch == '>') m_line.push_back('\\');
        if (ch == '\n' || ch == '\r' || ch == '\f' || ch == '\v')
            m_lineStart = true;
        else if (ch != ' ' && ch != '\t')
            m_lineStart = false;
        m_line.push_back(ch);

        // A line goes on once it ends, or once it is as long as a line may be
        if (ch == '\n') {
            out += m_line;
            m_line.clear();
        } else if (m_line.size() >= m_maxLine) {
            flush(out);
        }
    }
}

void LineSplitter::flush(std::string &out) noexcept {
    if (m_line.empty()) return;
    m_line.push_back('\n');
    out += m_line;
    m_line.clear();
    m_lineStart = true;
}

namespace sink {
namespace {

//-----------------------------------------------------------------------------
// THE PLATFORM
//-----------------------------------------------------------------------------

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

/// A pipe; neither end inheritable yet
bool makePipe(int fds[2]) noexcept {
    return ::_pipe(fds, 64 * 1024, _O_BINARY | _O_NOINHERIT) == 0;
}

/// Put src on target (1 or 2): inherited by children, and the process's
/// standard handle, which a child started without its own handles gets
bool moveOnto(int src, int target) noexcept {
    if (::_dup2(src, target) != 0) return false;
    if (!setInherit(target, true)) return false;
    ::SetStdHandle(target == 1 ? STD_OUTPUT_HANDLE : STD_ERROR_HANDLE,
                   osHandle(target));
    return true;
}

int closeFd(int fd) noexcept { return ::_close(fd); }

int openNull() noexcept { return ::_open(NullDevice, _O_WRONLY | _O_BINARY); }

/// Wait at most ms for bytes to read: how many are waiting (0 when none
/// came), ended set once every writer is gone. The reader then reads only
/// those bytes, so it never blocks in a read: a synchronous pipe handle
/// serializes its I/O, and a read blocked on it would hold any other call
/// on it (the reason nothing else ever touches the read end)
size_t waitForData(int fd, uint32_t ms, bool &ended) noexcept {
    const auto until =
        std::chrono::steady_clock::now() + std::chrono::milliseconds(ms);
    uint32_t pause = 1;
    ended = false;
    for (;;) {
        DWORD avail = 0;
        if (!::PeekNamedPipe(osHandle(fd), nullptr, 0, nullptr, &avail,
                             nullptr)) {
            ended = true;
            return 0;
        }
        if (avail > 0) return avail;
        if (std::chrono::steady_clock::now() >= until) return 0;
        std::this_thread::sleep_for(std::chrono::milliseconds(pause));
        pause = std::min<uint32_t>(pause * 2, 8);
    }
}

long readSome(int fd, char *buf, size_t size) noexcept {
    return ::_read(fd, buf, static_cast<unsigned>(size));
}

long writeSome(int fd, const char *buf, size_t size) noexcept {
    return ::_write(fd, buf, static_cast<unsigned>(size));
}
#else
const char *const NullDevice = "/dev/null";

/// A copy of fd that no child process inherits
int privateCopy(int fd) noexcept { return ::fcntl(fd, F_DUPFD_CLOEXEC, 3); }

/// The same: POSIX descriptors have no text mode
int rawCopy(int fd) noexcept { return privateCopy(fd); }

/// A pipe; both ends closed on exec until one is moved onto 1 or 2
bool makePipe(int fds[2]) noexcept {
    if (::pipe(fds) != 0) return false;
    ::fcntl(fds[0], F_SETFD, FD_CLOEXEC);
    ::fcntl(fds[1], F_SETFD, FD_CLOEXEC);
    return true;
}

/// Put src on target (1 or 2); dup2 clears close-on-exec, so children inherit
/// it
bool moveOnto(int src, int target) noexcept {
    return ::dup2(src, target) == target;
}

int closeFd(int fd) noexcept { return ::close(fd); }

int openNull() noexcept { return ::open(NullDevice, O_WRONLY | O_CLOEXEC); }

/// Wait at most ms for bytes to read: SIZE_MAX when the pipe is readable (a
/// read then returns what is there, or 0 at its end), 0 when nothing came
size_t waitForData(int fd, uint32_t ms, bool &ended) noexcept {
    pollfd p{fd, POLLIN, 0};
    ended = false;
    for (;;) {
        const int n = ::poll(&p, 1, static_cast<int>(ms));
        if (n < 0 && errno == EINTR) continue;
        return n != 0 ? SIZE_MAX : 0;
    }
}

long readSome(int fd, char *buf, size_t size) noexcept {
    for (;;) {
        const auto n = ::read(fd, buf, size);
        if (n < 0 && errno == EINTR) continue;
        return static_cast<long>(n);
    }
}

long writeSome(int fd, const char *buf, size_t size) noexcept {
    for (;;) {
        const auto n = ::write(fd, buf, size);
        if (n < 0 && errno == EINTR) continue;
        return static_cast<long>(n);
    }
}
#endif

/// Write every byte, or stop at the first failure (the reader is gone)
void writeAll(int fd, const std::string &data) noexcept {
    size_t done = 0;
    while (done < data.size()) {
        const auto n = writeSome(fd, data.data() + done, data.size() - done);
        if (n <= 0) return;
        done += static_cast<size_t>(n);
    }
}

//-----------------------------------------------------------------------------
// THE STREAMS
//-----------------------------------------------------------------------------

/// One stream the sink stands in front of
struct Stream {
    /// The descriptor node code writes to: 1 or 2
    int target = -1;
    /// The read end of the pipe now on target
    int readFd = -1;
    /// The real stream, written as raw bytes
    int realFd = -1;
    /// Written under the log's console lock: stdout, which carries the frames
    bool underLock = false;
    /// Waits that found the pipe empty with no unfinished line held: drain
    /// reads it, never the pipe itself
    std::atomic<uint64_t> emptyPolls{0};
};

/// How long the reader waits for bytes before it counts the pipe empty
inline constexpr uint32_t IdleMs = 50;

Stream g_streams[2];
std::atomic<bool> g_installed{false};
std::atomic<bool> g_stopped{false};

/// Write the lines a read completed on to the real stream
void forward(Stream &stream, std::string &out) noexcept {
    if (out.empty()) return;
    // Once stopped, nothing more goes out, and no lock is taken: the
    // process is ending
    if (!g_stopped.load()) {
        if (stream.underLock) {
            auto guard = ap::log::consoleLock();
            writeAll(stream.realFd, out);
        } else {
            writeAll(stream.realFd, out);
        }
    }
    out.clear();
}

/// The reader of one stream, until its pipe ends
void readLoop(Stream &stream) noexcept {
    LineSplitter splitter{MaxLine};
    std::string out;
    std::vector<char> buf(64 * 1024);
    for (;;) {
        // Step 1: wait for bytes; an unfinished line waits for its end
        // PartialMs at most, then is ended by the sink, so a frame written
        // after it starts a line
        bool ended = false;
        const auto ready = waitForData(
            stream.readFd, splitter.pending() ? PartialMs : IdleMs, ended);
        if (ended) break;
        if (!ready) {
            if (splitter.pending()) {
                splitter.flush(out);
                forward(stream, out);
            } else {
                ++stream.emptyPolls;
            }
            continue;
        }

        // Step 2: what is there, cut into lines and written on
        const auto n =
            readSome(stream.readFd, buf.data(), std::min(ready, buf.size()));
        if (n <= 0) break;
        splitter.feed({buf.data(), static_cast<size_t>(n)}, out);
        forward(stream, out);
    }

    // Every writer is gone: the held line goes on
    splitter.flush(out);
    forward(stream, out);
}

/// Close each descriptor that was made
void closeAll(std::initializer_list<int> fds) noexcept {
    for (int fd : fds)
        if (fd >= 0) closeFd(fd);
}

}  // namespace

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
    int pipes[2][2] = {{-1, -1}, {-1, -1}};
    for (int i = 0; i < 2; i++) {
        raw[i] = rawCopy(targets[i]);
        if (real < 0 || raw[i] < 0 || !makePipe(pipes[i])) {
            const auto ccode =
                APERR(errno, "The output sink could not be made", targets[i]);
            closeAll({real, raw[0], raw[1], pipes[0][0], pipes[0][1],
                      pipes[1][0], pipes[1][1]});
            return ccode;
        }
    }

    // Step 3: the log's stream, when it is stdout, is the real stdout from
    // now on: every frame goes there directly
    FILE *logOut = nullptr;
    if (ap::log::options().logFile == stdout) {
#if ROCKETRIDE_PLAT_WIN
        logOut = ::_fdopen(real, "w");
#else
        logOut = ::fdopen(real, "w");
#endif
        if (!logOut) {
            const auto ccode =
                APERR(errno, "The output sink could not open the real stdout");
            closeAll({real, raw[0], raw[1], pipes[0][0], pipes[0][1],
                      pipes[1][0], pipes[1][1]});
            return ccode;
        }
    } else {
        closeFd(real);
    }

    // Step 4: 1 and 2 onto the pipes, under the console lock so no log line
    // is half written while its stream moves
    int failed = 0;
    {
        auto guard = ap::log::consoleLock();
        for (int i = 0; i < 2 && !failed; i++) {
            if (!moveOnto(pipes[i][1], targets[i])) failed = targets[i];
            closeFd(pipes[i][1]);
        }
        if (logOut) ap::log::options().logFile = logOut;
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
        stream.readFd = pipes[i][0];
        stream.realFd = raw[i];
        stream.underLock = targets[i] == 1;
        std::thread([&stream] { readLoop(stream); }).detach();
    }
    g_installed = true;
    return {};
}

void drain(uint32_t boundMs) noexcept {
    if (!g_installed.load() || g_stopped.load()) return;

    // Done once each reader has found its pipe empty, with no unfinished
    // line held, in two waits counted after this call began: the second of
    // them started after the first ended, so after every byte written
    // before this call was read and written on. Read off the readers'
    // counts only: a call on a pipe's read end would wait on a read
    const uint64_t from[2] = {g_streams[0].emptyPolls.load(),
                              g_streams[1].emptyPolls.load()};
    const auto until =
        std::chrono::steady_clock::now() + std::chrono::milliseconds(boundMs);
    while (std::chrono::steady_clock::now() < until) {
        if (g_streams[0].emptyPolls.load() >= from[0] + 2 &&
            g_streams[1].emptyPolls.load() >= from[1] + 2)
            return;
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
    }
}

void uninstall() noexcept {
    if (!g_installed.load() || g_stopped.load()) return;

    // Step 1: what is written so far goes out
    std::fflush(stdout);
    std::fflush(stderr);
    drain(1000);

    // Step 2: the readers write nothing more, and 1 and 2 go to the null
    // device, so a late writer never waits on a pipe nobody empties
    g_stopped = true;
    const int null = openNull();
    if (null < 0) return;
    for (int target : {1, 2}) moveOnto(null, target);
    closeFd(null);
}

bool installed() noexcept { return g_installed.load(); }

}  // namespace sink
}  // namespace engine::monitor
