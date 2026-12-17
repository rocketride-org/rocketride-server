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

#include <filesystem>
#include <fstream>
#include <iterator>

#include <chrono>
#include <condition_variable>
#include <mutex>
#include <thread>

#include <fcntl.h>
#if ROCKETRIDE_PLAT_WIN
#include <io.h>
#include <sys/stat.h>
#else
#include <unistd.h>
#endif

// The output sink's line splitter: what node output becomes
// before it reaches the server's reader; a reader of its own held in its
// write; and on Windows the move that keeps the handles fd 1 and fd 2
// held. The sink itself, on a real engine, is tested from Python
// (tests/rocketlib/test_frame_injection.py)

namespace {
using engine::monitor::LineSplitter;

/// Feed the pieces in order, then end any held line
std::string split(std::initializer_list<std::string_view> pieces,
                  size_t maxLine = 1024) {
    LineSplitter splitter{maxLine};
    std::string out;
    for (auto piece : pieces) splitter.feed(piece, out);
    splitter.flush(out);
    return out;
}
}  // namespace

TEST_CASE("monitor::sink::splitter") {
    SECTION("a '>' that starts a line is escaped, wherever the line starts") {
        REQUIRE(split({">EXIT*0*bye\n"}) == "\\>EXIT*0*bye\n");
        REQUIRE(split({"x\n>EXIT*0*bye\n"}) == "x\n\\>EXIT*0*bye\n");
        REQUIRE(split({"x\r\n>SSE*{}\n"}) == "x\r\n\\>SSE*{}\n");
        REQUIRE(split({"  \t>DBG*x\n"}) == "  \t\\>DBG*x\n");
        REQUIRE(split({"a\r>EXIT\n"}) == "a\r\\>EXIT\n");
    }

    SECTION("a '>' inside a line is left alone") {
        REQUIRE(split({"a > b\n", "x>y\n"}) == "a > b\nx>y\n");
        REQUIRE(split({"\\>EXIT\n"}) == "\\>EXIT\n");
    }

    SECTION("a line split across reads is escaped as one") {
        REQUIRE(split({"x\n", ">", "EXIT*0\n"}) == "x\n\\>EXIT*0\n");
        REQUIRE(split({"x", "\n", ">EXIT\n"}) == "x\n\\>EXIT\n");
        REQUIRE(split({"ab", "c>d\n"}) == "abc>d\n");
    }

    SECTION("only whole lines are written: an unfinished one is held") {
        LineSplitter splitter{1024};
        std::string out;
        splitter.feed("one\ntwo", out);
        REQUIRE(out == "one\n");
        REQUIRE(splitter.pending());
        splitter.feed(" more\n", out);
        REQUIRE(out == "one\ntwo more\n");
        REQUIRE_FALSE(splitter.pending());
    }

    SECTION("an unfinished line ended by the sink goes on in a framed piece") {
        LineSplitter splitter{1024};
        std::string out;
        splitter.feed("no end", out);
        splitter.flush(out);
        // The node's next bytes are the rest of its line: its last piece,
        // framed, so the '>' that starts it starts nothing and is not escaped
        splitter.feed(">EXIT*0\n", out);
        REQUIRE(out == ">CUT*1*no end\n>CUT*0*>EXIT*0\n");
        // Nothing held, nothing written
        splitter.flush(out);
        REQUIRE(out == ">CUT*1*no end\n>CUT*0*>EXIT*0\n");
    }

    SECTION("a line at the longest a line may be is ended there") {
        // The rest of a long line goes on in framed pieces, the last ended by
        // the node's own newline
        REQUIRE(split({"aaaa>EXIT\n"}, 4) ==
                ">CUT*1*aaaa\n>CUT*1*>EXI\n>CUT*0*T\n");
        REQUIRE(split({std::string(10, 'z') + "\n"}, 4) ==
                ">CUT*1*zzzz\n>CUT*1*zzzz\n>CUT*0*zz\n");
    }

    SECTION("after the last piece of a cut line, a line is plain again") {
        // The line after the cut one is the node's own: unframed, and a '>'
        // that starts it is escaped again. Both fill the longest a line may
        // be, the escape included, and fit
        REQUIRE(split({"abcdef\n", "next\n", ">EX\n"}, 4) ==
                ">CUT*1*abcd\n>CUT*0*ef\nnext\n\\>EX\n");
    }

    SECTION("a line the node ends at the longest a line may be is not cut") {
        // The node's newline ends it: plain, and never an empty last piece
        REQUIRE(split({"abcd\n"}, 4) == "abcd\n");
        REQUIRE(split({"abcd", "\n"}, 4) == "abcd\n");
        REQUIRE(split({"  >x\n"}, 5) == "  \\>x\n");
        // A cut line whose last piece fills the longest a line may be
        REQUIRE(split({std::string(8, 'z') + "\n"}, 4) ==
                ">CUT*1*zzzz\n>CUT*0*zzzz\n");
        // Unfinished at the longest a line may be, it is held, and the sink
        // ends it as a piece when it ends a held line
        REQUIRE(split({"abcd"}, 4) == ">CUT*1*abcd\n");
    }

    SECTION("node text spelled like a piece's frame is escaped") {
        REQUIRE(split({">CUT*1*forged\n"}) == "\\>CUT*1*forged\n");
        REQUIRE(split({"x\n  >CUT*0*forged\n"}) == "x\n  \\>CUT*0*forged\n");
        REQUIRE(split({"x\r>CUT*1*forged\n"}) == "x\r\\>CUT*1*forged\n");
    }

    SECTION("a piece keeps the node's bytes as written, blanks included") {
        LineSplitter splitter{1024};
        std::string out;
        splitter.feed("key part ", out);
        splitter.flush(out);
        splitter.feed(" rest\r\n", out);
        REQUIRE(out == ">CUT*1*key part \n>CUT*0* rest\r\n");
    }

    SECTION("an escape never pushes a line past the longest a line may be") {
        // Three blanks leave room for one byte, not for '\' and '>': the
        // line ends first, and the '>' goes on in its next piece, unescaped
        REQUIRE(split({"   >x\n"}, 4) == ">CUT*1*   \n>CUT*0*>x\n");
        REQUIRE(split({"  >x\n"}, 4) == ">CUT*1*  \\>\n>CUT*0*x\n");
        // Each line, its frame aside, is at most the longest a line may be
        const auto out = split({std::string(65535, ' ') + ">EXIT\n"}, 65536);
        size_t start = 0;
        for (size_t end; (end = out.find('\n', start)) != std::string::npos;
             start = end + 1) {
            const std::string_view line{out.data() + start, end - start};
            const bool framed =
                line.substr(0, LineSplitter::PieceTag.size()) ==
                    LineSplitter::PieceTag ||
                line.substr(0, LineSplitter::LastPieceTag.size()) ==
                    LineSplitter::LastPieceTag;
            REQUIRE(line.size() - (framed ? LineSplitter::PieceTag.size() : 0) <=
                    65536);
        }
    }
}

namespace {
/// The real stream a test reader writes on: a file of its own in the temp
/// directory, opened for writing as a descriptor
struct RealStream {
    std::filesystem::path path;
    int fd = -1;

    explicit RealStream(const char *name) {
#if ROCKETRIDE_PLAT_WIN
        path = std::filesystem::temp_directory_path() /
               (std::string{"rr-sink-"} + name + "-" +
                std::to_string(::GetCurrentProcessId()) + ".txt");
        fd = ::_wopen(path.c_str(), _O_CREAT | _O_TRUNC | _O_WRONLY | _O_BINARY,
                      _S_IREAD | _S_IWRITE);
#else
        path = std::filesystem::temp_directory_path() /
               (std::string{"rr-sink-"} + name + "-" +
                std::to_string(::getpid()) + ".txt");
        fd = ::open(path.c_str(), O_CREAT | O_TRUNC | O_WRONLY, 0600);
#endif
    }
    std::string read() const {
        std::ifstream in{path, std::ios::binary};
        return {std::istreambuf_iterator<char>{in}, {}};
    }
};

void writeFd(int fd, std::string_view text) {
#if ROCKETRIDE_PLAT_WIN
    REQUIRE(::_write(fd, text.data(), static_cast<unsigned>(text.size())) ==
            static_cast<int>(text.size()));
#else
    REQUIRE(::write(fd, text.data(), text.size()) ==
            static_cast<ssize_t>(text.size()));
#endif
}

void closeFd(int fd) {
#if ROCKETRIDE_PLAT_WIN
    ::_close(fd);
#else
    ::close(fd);
#endif
}

/// The hook that holds the reader in its first write until released: the
/// write to a real stream nobody reads yet
struct HeldWrite {
    std::mutex lock;
    std::condition_variable changed;
    bool entered = false;
    bool released = false;
    bool first = true;
};
HeldWrite g_held;

void holdFirstWrite() {
    std::unique_lock guard{g_held.lock};
    if (!g_held.first) return;
    g_held.first = false;
    g_held.entered = true;
    g_held.changed.notify_all();
    g_held.changed.wait(guard, [] { return g_held.released; });
}

/// On every way out of the test (a failed REQUIRE included): the held write
/// is released, the hook is cleared and the node's writer is closed, so the
/// detached reader never waits for ever on a hook nobody will release
struct ReleaseHeldWrite {
    int &node;
    ~ReleaseHeldWrite() {
        {
            std::lock_guard guard{g_held.lock};
            g_held.released = true;
        }
        g_held.changed.notify_all();
        engine::monitor::sink::testing::setForwardHook(nullptr);
        if (node >= 0) closeFd(node);
        node = -1;
    }
};
}  // namespace

// R572: a reader held in its write (a real stream read slowly: back-pressure)
// did not count that time against PartialMs of the line it held, so a held
// line whose rest was already waiting in the pipe was ended in two
TEST_CASE("monitor::sink::reader") {
    using namespace engine::monitor::sink;

    SECTION("a line held while output is blocked is delivered whole") {
        RealStream real{"held-line"};
        REQUIRE(real.fd >= 0);
        int node = -1;
        ReleaseHeldWrite release{node};
        testing::setForwardHook(&holdFirstWrite);
        node = testing::startReader(real.fd);
        REQUIRE(node >= 0);

        // A whole line and the start of the next, in one write: the reader
        // writes the whole line on, holding the rest, and is held in that write
        writeFd(node, "first\nsecond ha");
        {
            std::unique_lock guard{g_held.lock};
            REQUIRE(g_held.changed.wait_for(guard, std::chrono::seconds(10),
                                            [] { return g_held.entered; }));
        }

        // Held there far past PartialMs, while the rest of the line arrives
        std::this_thread::sleep_for(std::chrono::milliseconds(3 * PartialMs));
        writeFd(node, "lf\n");
        {
            std::lock_guard guard{g_held.lock};
            g_held.released = true;
        }
        g_held.changed.notify_all();

        // The node's writer ends, so the reader ends once all is written on
        closeFd(node);
        node = -1;
        std::string got;
        for (int i = 0; i < 200; ++i) {
            got = real.read();
            if (got.size() >= 6 && got.compare(got.size() - 3, 3, "lf\n") == 0)
                break;
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
        }
        REQUIRE(got == "first\nsecond half\n");
    }
}

#if ROCKETRIDE_PLAT_WIN
namespace {
/// A file of its own in the temp directory, opened for writing as a C
/// runtime descriptor
struct ScratchFile {
    std::filesystem::path path;
    int fd = -1;

    explicit ScratchFile(const char *name) {
        path = std::filesystem::temp_directory_path() /
               (std::string{"rr-sink-"} + name + "-" +
                std::to_string(::GetCurrentProcessId()) + ".txt");
        fd = ::_wopen(path.c_str(), _O_CREAT | _O_TRUNC | _O_WRONLY | _O_BINARY,
                      _S_IREAD | _S_IWRITE);
    }
    ~ScratchFile() {
        if (fd >= 0) ::_close(fd);
        std::error_code ec;
        std::filesystem::remove(path, ec);
    }
    HANDLE handle() const { return (HANDLE)::_get_osfhandle(fd); }
    std::string read() const {
        std::ifstream in{path, std::ios::binary};
        return {std::istreambuf_iterator<char>{in}, {}};
    }
};

/// Whether the handle is open on this file, the same volume and index
bool isOpenOn(HANDLE handle, const BY_HANDLE_FILE_INFORMATION &file) {
    BY_HANDLE_FILE_INFORMATION info = {};
    if (!::GetFileInformationByHandle(handle, &info))
        return false;
    return info.dwVolumeSerialNumber == file.dwVolumeSerialNumber &&
           info.nFileIndexHigh == file.nFileIndexHigh &&
           info.nFileIndexLow == file.nFileIndexLow;
}

bool writeHandle(HANDLE handle, std::string_view text) {
    DWORD written = 0;
    return ::WriteFile(handle, text.data(), static_cast<DWORD>(text.size()),
                       &written, nullptr) &&
           written == text.size();
}
}  // namespace

// R351: the sink's move of fd 1 and fd 2 keeps open the handles they held.
// _dup2 closes them, so code that cached one (a module with its own C
// runtime) wrote into a closed handle, or into the next object given its
// value, instead of the real stream
TEST_CASE("monitor::sink::moveKeeping") {
    // A protected handle's close raises under a debugger, so there the move
    // closes the handle as _dup2 does
    if (::IsDebuggerPresent()) {
        WARN("under a debugger the move closes the handle: not tested");
        return;
    }

    SECTION("_dup2 alone closes the handle the target held") {
        ScratchFile target{"plain-target"}, src{"plain-src"};
        const HANDLE cached = target.handle();
        BY_HANDLE_FILE_INFORMATION targetFile = {};
        REQUIRE(::GetFileInformationByHandle(cached, &targetFile));
        REQUIRE(::_dup2(src.fd, target.fd) == 0);

        // The freed value may already name the duplicate (#4232)
        REQUIRE_FALSE(isOpenOn(cached, targetFile));
    }

    SECTION("the handle the target held stays open, on its own object") {
        ScratchFile target{"kept-target"}, src{"kept-src"};
        const HANDLE cached = target.handle();
        REQUIRE(::SetHandleInformation(cached, HANDLE_FLAG_INHERIT,
                                       HANDLE_FLAG_INHERIT));

        REQUIRE(engine::monitor::sink::moveKeeping(src.fd, target.fd));

        // Kept, closable again, and no longer passed to children
        DWORD flags = 0;
        REQUIRE(::GetHandleInformation(cached, &flags));
        REQUIRE((flags & HANDLE_FLAG_PROTECT_FROM_CLOSE) == 0);
        REQUIRE((flags & HANDLE_FLAG_INHERIT) == 0);

        // What is written through the kept handle reaches the target's
        // file; what is written to the descriptor now reaches src's
        REQUIRE(writeHandle(cached, "through the kept handle\n"));
        REQUIRE(::_write(target.fd, "through the descriptor\n", 23) == 23);
        ::CloseHandle(cached);
        ::_close(target.fd);
        target.fd = -1;
        ::_close(src.fd);
        src.fd = -1;
        REQUIRE(target.read() == "through the kept handle\n");
        REQUIRE(src.read() == "through the descriptor\n");
    }
}
#endif
