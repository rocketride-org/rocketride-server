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

#include <cstring>
#include <limits>

#if !ROCKETRIDE_PLAT_WIN
#include <poll.h>
#include <unistd.h>
#endif

namespace rocketride::launch {
namespace {

using Clock = std::chrono::steady_clock;

/// One read from stdin takes at most this many bytes
constexpr size_t ChunkBytes = 64 * 1024;

/// What readSome returns when the deadline passed with nothing to read
constexpr size_t TimedOut = std::numeric_limits<size_t>::max();

#if ROCKETRIDE_PLAT_WIN
/// How often an empty pipe is looked at again while the line is awaited
constexpr DWORD PipePollMs = 5;
#endif

/// Guards the line held: the Python data server asks for its egress section
/// on its own thread while the task thread merges it
std::mutex &heldLock() noexcept {
    static std::mutex lock;
    return lock;
}

/// The line, parsed; null until one is read (guarded by heldLock)
json::Value &held() noexcept {
    static json::Value value;
    return value;
}

/// The size of the line held, its newline not counted (guarded by heldLock)
size_t &heldSize() noexcept {
    static size_t bytes = 0;
    return bytes;
}

/// Whether a task took the line: the process's task does, once; a later
/// task (an Exec job) never gets the engine's secrets (guarded by heldLock)
bool &merged() noexcept {
    static bool done = false;
    return done;
}

/// Zero a buffer through a volatile pointer, so the writes are not dropped
/// as dead stores before the memory is freed
void wipe(char *data, size_t count) noexcept {
    volatile char *at = data;
    while (count--) *at++ = 0;
}

/// Milliseconds left before the deadline, 0 once it passed
int64_t msLeft(Clock::time_point deadline) noexcept {
    const auto left = std::chrono::duration_cast<std::chrono::milliseconds>(
                          deadline - Clock::now())
                          .count();
    return left > 0 ? left : 0;
}

#if ROCKETRIDE_PLAT_WIN
//-------------------------------------------------------------------------
/// @details
///		Refuse a console stdin. The line comes only through a pipe from
///		the server; a console's ReadFile in line-input mode waits for
///		Enter, past the deadline, once a single key signals the handle
//-------------------------------------------------------------------------
Error checkSource() noexcept {
    HANDLE in = ::GetStdHandle(STD_INPUT_HANDLE);
    if (in == INVALID_HANDLE_VALUE || in == nullptr)
        return APERR(Ec::Read,
                     "the engine has no stdin to read the launch line from");
    DWORD mode = 0;
    if (::GetFileType(in) == FILE_TYPE_CHAR && ::GetConsoleMode(in, &mode))
        return APERR(Ec::InvalidParam,
                     "stdin is a console; the launch line comes only "
                     "through a pipe from the server");
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Refuse bytes already waiting on stdin once the line's newline was
///		read, wherever the last read ended. Never waits: the server keeps
///		stdin open. A pipe is peeked; a file is read one byte ahead (a
///		file read never blocks, and the run is refused when it finds one)
//-------------------------------------------------------------------------
Error refuseTrailing() noexcept {
    HANDLE in = ::GetStdHandle(STD_INPUT_HANDLE);
    const DWORD type = ::GetFileType(in);
    size_t waiting = 0;
    if (type == FILE_TYPE_PIPE) {
        DWORD available = 0;
        if (!::PeekNamedPipe(in, nullptr, 0, nullptr, &available, nullptr)) {
            const DWORD error = ::GetLastError();
            if (error == ERROR_BROKEN_PIPE || error == ERROR_HANDLE_EOF)
                return {};
            return APERR(error,
                         "stdin could not be read after the launch line");
        }
        waiting = available;
    } else if (type == FILE_TYPE_DISK) {
        char next = 0;
        DWORD got = 0;
        DWORD error = 0;
        if (!::ReadFile(in, &next, 1, &got, nullptr)) error = ::GetLastError();
        wipe(&next, 1);
        if (error) {
            if (error == ERROR_HANDLE_EOF) return {};
            return APERR(error,
                         "stdin could not be read after the launch line");
        }
        waiting = got;
    }
    if (waiting)
        return APERR(Ec::InvalidParam, "data follows the launch line on stdin");
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Read at most room bytes of stdin, waiting no later than the
///		deadline. A blocking ReadFile has no timeout, so a pipe (the
///		server's, made by asyncio) is looked at with PeekNamedPipe until
///		bytes are there, and then exactly those are read: the read never
///		blocks. A console never gets here (checkSource refuses it). A
///		file is read as it is.
///	@param[out]	into
///		Where the bytes go
///	@param[in]	room
///		At most this many
///	@param[in]	deadline
///		When to stop waiting
///	@returns
///		The count read; 0 at the end of stdin; TimedOut past the deadline
//-------------------------------------------------------------------------
ErrorOr<size_t> readSome(char *into, size_t room,
                         Clock::time_point deadline) noexcept {
    HANDLE in = ::GetStdHandle(STD_INPUT_HANDLE);
    if (in == INVALID_HANDLE_VALUE || in == nullptr)
        return APERR(Ec::Read,
                     "the engine has no stdin to read the launch line from");
    const DWORD type = ::GetFileType(in);
    DWORD want = static_cast<DWORD>(std::min<size_t>(room, MAXDWORD));

    while (true) {
        const auto left = msLeft(deadline);
        if (!left) return TimedOut;

        if (type == FILE_TYPE_PIPE) {
            DWORD available = 0;
            if (!::PeekNamedPipe(in, nullptr, 0, nullptr, &available,
                                 nullptr)) {
                const DWORD error = ::GetLastError();
                if (error == ERROR_BROKEN_PIPE || error == ERROR_HANDLE_EOF)
                    return size_t{0};
                return APERR(error,
                             "stdin could not be read for the launch line");
            }
            if (!available) {
                ::Sleep(
                    static_cast<DWORD>(std::min<int64_t>(left, PipePollMs)));
                continue;
            }
            want = std::min(want, available);
        }

        DWORD got = 0;
        if (!::ReadFile(in, into, want, &got, nullptr)) {
            const DWORD error = ::GetLastError();
            if (error == ERROR_BROKEN_PIPE || error == ERROR_HANDLE_EOF)
                return size_t{0};
            return APERR(error, "stdin could not be read for the launch line");
        }
        return static_cast<size_t>(got);
    }
}
#else
//-------------------------------------------------------------------------
/// @details
///		Refuse a terminal stdin, as a console is refused on Windows: the
///		line comes only through a pipe from the server
//-------------------------------------------------------------------------
Error checkSource() noexcept {
    if (::isatty(STDIN_FILENO))
        return APERR(Ec::InvalidParam,
                     "stdin is a terminal; the launch line comes only "
                     "through a pipe from the server");
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Refuse bytes already waiting on stdin once the line's newline was
///		read, wherever the last read ended. Never waits: the server keeps
///		stdin open. poll() with no timeout says whether a read would
///		block (a file always reads at once); then one byte is read ahead,
///		and the run is refused when it finds one
//-------------------------------------------------------------------------
Error refuseTrailing() noexcept {
    while (true) {
        pollfd ready{STDIN_FILENO, POLLIN, 0};
        const int polled = ::poll(&ready, 1, 0);
        if (polled < 0) {
            if (errno == EINTR) continue;
            return APERR(errno,
                         "stdin could not be read after the launch line");
        }
        if (polled == 0) return {};

        // Readable, at its end, or hung up: the read says which
        char next = 0;
        const auto got = ::read(STDIN_FILENO, &next, 1);
        const int error = errno;
        wipe(&next, 1);
        if (got < 0) {
            if (error == EINTR) continue;
            if (error == EAGAIN) return {};
            return APERR(error,
                         "stdin could not be read after the launch line");
        }
        if (got > 0)
            return APERR(Ec::InvalidParam,
                         "data follows the launch line on stdin");
        return {};
    }
}

//-------------------------------------------------------------------------
/// @details
///		Read at most room bytes of stdin, waiting no later than the
///		deadline: poll() with the time left, then one read() of what is
///		there, so the read never blocks past the deadline. A pipe and a
///		file poll; a terminal never gets here (checkSource refuses it)
///	@param[out]	into
///		Where the bytes go
///	@param[in]	room
///		At most this many
///	@param[in]	deadline
///		When to stop waiting
///	@returns
///		The count read; 0 at the end of stdin; TimedOut past the deadline
//-------------------------------------------------------------------------
ErrorOr<size_t> readSome(char *into, size_t room,
                         Clock::time_point deadline) noexcept {
    while (true) {
        const auto left = msLeft(deadline);
        if (!left) return TimedOut;

        pollfd ready{STDIN_FILENO, POLLIN, 0};
        const int polled = ::poll(&ready, 1, static_cast<int>(left));
        if (polled < 0) {
            if (errno == EINTR) continue;
            return APERR(errno, "stdin could not be read for the launch line");
        }
        if (polled == 0) continue;

        // Readable, at its end, or hung up: the read says which
        const auto got = ::read(STDIN_FILENO, into, room);
        if (got < 0) {
            if (errno == EINTR || errno == EAGAIN) continue;
            return APERR(errno, "stdin could not be read for the launch line");
        }
        return static_cast<size_t>(got);
    }
}
#endif

//-------------------------------------------------------------------------
/// @details
///		Check the parsed line's shape: an object of version Version, its
///		egress an object when given, its env an object of strings when
///		given. The causes name a member, never a value
///	@param[in]	parsed
///		The line, parsed
//-------------------------------------------------------------------------
Error checkShape(const json::Value &parsed) noexcept {
    if (!parsed.isObject())
        return APERR(Ec::InvalidParam, "the launch line is not a JSON object");
    if (!parsed.isMember("v") || !parsed["v"].isInt() ||
        parsed["v"].asInt() != Version)
        return APERR(Ec::InvalidParam,
                     _ts("the launch line has an unknown version (this "
                         "engine reads version ",
                         Version, ")"));
    if (parsed.isMember("egress") && !parsed["egress"].isNull() &&
        !parsed["egress"].isObject())
        return APERR(Ec::InvalidParam,
                     "the launch line's egress is not an object");
    if (parsed.isMember("env")) {
        const auto &env = parsed["env"];
        bool strings = env.isObject();
        if (strings)
            for (const auto &value : env)
                if (!value.isString()) strings = false;
        if (!strings)
            return APERR(Ec::InvalidParam,
                         "the launch line's env is not an object of strings");
    }
    return {};
}

}  // namespace

//-------------------------------------------------------------------------
/// @details
///		Read the launch line from stdin, parse and hold it. The bytes go
///		into one buffer made once at its full size, so no reallocation
///		leaves a copy of the line in freed memory, and the buffer is wiped
///		however the read ends. Only the line is read: bytes after its
///		newline are refused, never left for a child to find
//-------------------------------------------------------------------------
Error read() noexcept {
    try {
        const auto deadline =
            Clock::now() + std::chrono::milliseconds(TimeoutMs);

        // The line's text, wiped when it goes out of scope
        struct Buffer {
            std::vector<char> bytes;
            ~Buffer() { wipe(bytes.data(), bytes.size()); }
        } buffer{std::vector<char>(MaxBytes + ChunkBytes)};
        char *text = buffer.bytes.data();

        // Step 1: the bytes up to the newline, within the cap and the time,
        // from the server's pipe: a console or terminal is refused
        if (auto ccode = checkSource()) return ccode;
        size_t used = 0;
        size_t length = 0;
        bool found = false;
        while (true) {
            const auto room = std::min(ChunkBytes, buffer.bytes.size() - used);
            auto got = readSome(text + used, room, deadline);
            if (!got) return got.ccode();
            if (*got == TimedOut)
                return APERR(Ec::Timeout, _ts("no launch line on stdin within ",
                                              TimeoutMs / 1000, " s"));
            if (*got == 0)
                return APERR(Ec::Read,
                             "stdin closed before the launch line arrived");

            const auto *newline =
                static_cast<const char *>(std::memchr(text + used, '\n', *got));
            used += *got;
            if (newline) {
                length = static_cast<size_t>(newline - text);
                if (length + 1 != used)
                    return APERR(Ec::InvalidParam,
                                 "data follows the launch line on stdin");
                // The newline may end a read exactly: bytes already waiting
                // past it are refused too, without waiting for more
                if (auto ccode = refuseTrailing()) return ccode;
                found = true;
                break;
            }

            // Past the cap with no newline: no need to wait for the rest
            if (used > MaxBytes) break;
        }
        if (!found || length > MaxBytes)
            return APERR(
                Ec::InvalidParam,
                _ts("the launch line is over its cap of ", MaxBytes, " bytes"));

        // Step 2: parsed with a reader alone: json::parse logs what it
        // parsed, and the reader's messages can quote the text, so neither
        // is used (no error text is asked for). The whole line is one JSON
        // value: anything but whitespace after it, a comment included, is
        // refused (failIfExtra; the old Reader stopped at the value's end).
        // strictRoot is what makes failIfExtra refuse a bare token after the
        // value in this jsoncpp: without it, trailing text that lexes as an
        // error token (`{...}garbage`) passes (jsoncpp.cpp, OurReader::parse).
        // It also requires an object or array root, which refuses nothing a
        // valid line can be (checkShape wants an object). A line may end in
        // CR (a CRLF writer)
        size_t end = length;
        if (end && text[end - 1] == '\r') --end;
        json::Value parsed;
        bool parsedOk = false;
        try {
            json::CharReaderBuilder builder;
            builder["collectComments"] = false;
            builder["allowComments"] = false;
            builder["failIfExtra"] = true;
            builder["strictRoot"] = true;
            const std::unique_ptr<json::CharReader> reader{
                builder.newCharReader()};
            parsedOk = reader->parse(text, text + end, &parsed, nullptr);
        } catch (...) {
            parsedOk = false;
        }
        if (!parsedOk)
            return APERR(Ec::InvalidJson, "the launch line is not valid JSON");
        if (auto ccode = checkShape(parsed)) return ccode;

        // Step 3: held for the task's load and the data server
        std::lock_guard guard{heldLock()};
        held() = std::move(parsed);
        heldSize() = length;
        merged() = false;
        return {};
    } catch (...) {
        return APERR(Ec::Unexpected, "the launch line could not be read");
    }
}

//-------------------------------------------------------------------------
/// @details
///		The size of the line held, its newline not counted
//-------------------------------------------------------------------------
size_t size() noexcept {
    std::lock_guard guard{heldLock()};
    return heldSize();
}

//-------------------------------------------------------------------------
/// @details
///		The line held, parsed; null with none
//-------------------------------------------------------------------------
json::Value line() noexcept {
    std::lock_guard guard{heldLock()};
    return held();
}

//-------------------------------------------------------------------------
/// @details
///		The line's egress section; null with no line or no section
//-------------------------------------------------------------------------
json::Value egress() noexcept {
    std::lock_guard guard{heldLock()};
    const auto &current = held();
    if (!current.isObject() || !current.isMember("egress")) return {};
    return current["egress"];
}

//-------------------------------------------------------------------------
/// @details
///		Merge the line into a task that says one is due, in memory: its
///		env becomes the task's config.env (the file's is empty), and the
///		pipeline then reads the task as it always has. The line's egress
///		section is kept HELD here rather than copied into the task - the
///		engine installs no proxy from it any more, and the only reader
///		left is the Python data server, through egress()
///	@param[in,out]	task
///		The task JSON, as loaded
//-------------------------------------------------------------------------
Error merge(json::Value &task) noexcept {
    // Step 1: a task that names no line is left as it is
    if (!task.isObject() || !task.isMember("launchLine") ||
        task["launchLine"].isNull())
        return {};
    const auto &due = task["launchLine"];
    if (!due.isInt() || due.asInt() != Version)
        return APERR(Ec::InvalidParam,
                     _ts("the task expects a launch line of a version this "
                         "engine cannot read (it reads version ",
                         Version, ")"));

    // Step 2: the line, which only the process's task takes
    std::lock_guard guard{heldLock()};
    auto &current = held();
    if (!current.isObject())
        return APERR(Ec::InvalidParam,
                     "the task expects a launch line, and this engine was "
                     "started without one (--launch-line)");
    if (merged())
        return APERR(Ec::InvalidParam,
                     "the task expects a launch line, and an earlier task of "
                     "this engine took it");
    merged() = true;

    // Step 3: the secrets, into the task in memory. The egress section is
    // NOT copied in any more: egress::install read it from the task and is
    // gone, so the only reader left is the Python data server, which asks
    // for the section HELD here (engLib.launchEgress) or reads the task
    // FILE itself - neither of which goes through the task in memory
    if (current.isMember("env")) task["config"]["env"] = current["env"];

    // Step 4: the env values are the task's now; the engine keeps no other
    // copy. The egress section stays held for engLib.launchEgress()
    current.removeMember("env");
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Drop the line held, so a test can read another
//-------------------------------------------------------------------------
void reset() noexcept {
    std::lock_guard guard{heldLock()};
    held() = json::Value{};
    heldSize() = 0;
    merged() = false;
}

}  // namespace rocketride::launch
