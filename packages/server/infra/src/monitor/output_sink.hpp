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
// THE OUTPUT SINK
//
// Under the App monitor the engine's stdout carries its frames: a line that
// begins with '>' in column 0. Node code shares the process, so anything it
// writes to file descriptor 1 or 2 (print, os.write, a library's own
// handler, a C library, a child process it starts) reached the server's
// reader as it was, and a line of it could read as a frame.
//
// The sink moves fd 1 and fd 2 onto pipes. A reader thread per stream cuts
// what arrives into lines, puts a backslash before a '>' that starts a line,
// and writes whole lines on to the real stream; the engine's own log, which
// writes every frame, writes to the real stdout directly. The stdout reader
// writes under the log's console lock, so no node line lands inside a frame,
// and nothing that holds that lock writes to fd 1 or 2, so the two never
// wait on each other. A line is written only once it ends; one that would
// grow past MaxLine bytes, or that stays unfinished for PartialMs, is ended
// there with a newline of its own, so an unfinished node line never runs
// into the frame written after it. A line of MaxLine bytes that the node
// ends there is written whole.
//
// A line the sink ends itself is written as a piece of the node's line, in a
// frame of its own: ">CUT*1*" before a piece the node's line goes on after,
// ">CUT*0*" before the last piece, which the node's own newline ends. The
// server's reader reads the pieces as one line (a value printed across a cut
// is masked on both sides of it), and node text cannot write the frame: a
// '>' that starts a node line is escaped. Node text after a cut is inside a
// piece's frame, so a '>' that starts it starts nothing and is not escaped.
// A reader that does not know the frame shows each piece as an unknown
// control line, the node's text whole.
//
// NOT closed by the sink (in-process code can reach anything): a node that
// writes to the real descriptor itself (guessing its number, ctypes), and on
// Windows a module whose C runtime cached the original standard handles
// before the sink was installed (msvcrt.dll, a statically linked runtime).
// Such a module writes to the real streams, past the sink: the handles it
// cached are kept open, so it never writes into a closed handle, or into
// whatever object is given a closed handle's value next.
//-----------------------------------------------------------------------------

namespace rocketride::monitor {

//-----------------------------------------------------------------------------
/// @details
///		Cuts a stream of bytes into lines, escaping a '>' that starts a
///		line (also after blanks, as the log bindings do) and ending a line
///		before it grows past maxLine bytes. A line it ends itself goes out in
///		pieces, each in its frame (PieceTag, LastPieceTag). Pure: the sink's
///		readers feed it, and the tests do
//-----------------------------------------------------------------------------
class LineSplitter {
public:
    /// The frame of a piece of a node line the splitter ended itself (at
    /// maxLine, or by flush()): the node's line goes on in the next piece
    static constexpr std::string_view PieceTag = ">CUT*1*";

    /// The frame of the last piece of a line the splitter cut: the node's
    /// own newline ended it
    static constexpr std::string_view LastPieceTag = ">CUT*0*";

    //-----------------------------------------------------------------
    /// @details
    ///		A splitter that keeps a line to maxLine bytes (escapes
    ///		included, the frame and the newline not): the line is ended
    ///		when its next byte would not fit
    //-----------------------------------------------------------------
    explicit LineSplitter(size_t maxLine) noexcept : m_maxLine(maxLine) {}

    //-----------------------------------------------------------------
    /// @details
    ///		Take bytes; every line they complete is appended to out,
    ///		escaped and ending in '\n'; the end of a line it cut, in
    ///		LastPieceTag's frame. An unfinished line is held
    //-----------------------------------------------------------------
    void feed(std::string_view in, std::string &out) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		End the held line, if any, with a newline of its own and
    ///		append it to out in PieceTag's frame: what the node writes
    ///		next goes on that line, as its next piece
    //-----------------------------------------------------------------
    void flush(std::string &out) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Whether an unfinished line is held
    //-----------------------------------------------------------------
    bool pending() const noexcept { return !m_line.empty(); }

private:
    size_t m_maxLine;
    std::string m_line;
    bool m_lineStart = true;
    /// The node's line was cut and goes on: what is held is its next piece
    bool m_cut = false;
};

namespace sink {

/// The longest line the sink writes before ending it itself (bytes); far
/// below the server reader's limit, so no node line is ever cut by it
inline constexpr size_t MaxLine = 64 * 1024;

/// How long an unfinished line waits for its end before the sink ends it
inline constexpr uint32_t PartialMs = 200;

/// Once the exit has begun, how long a write to the real stderr may make no
/// progress before that stream is stalled and what follows is dropped
/// . Before the exit the write waits for ever, as a node's own
/// write to the real stderr did before the sink: back-pressure, never loss
inline constexpr uint32_t StallMs = 2000;

//-----------------------------------------------------------------------------
/// @details
///		Mark that the process's exit has begun: from now on
///		a write to the real stderr that makes no progress for StallMs
///		stalls that stream, and the sink drops what is written to stderr
///		after it, so fd 2 keeps draining and nothing waiting on it (the C
///		runtime's flush at Python's finalization or at the exit, or a dup2
///		onto fd 2) waits for ever on a real stderr nobody reads. Set at the
///		start of Python's finalization (an atexit hook registered at its
///		init), by the exit frame's path and by the monitor's deinit; a
///		global cancel (the server's stop) counts as the mark too. Once set
///		it stays set
//-----------------------------------------------------------------------------
void exitBegun() noexcept;

//-----------------------------------------------------------------------------
/// @details
///		Install the sink: fd 1 and fd 2 become pipes read by the sink, and
///		the log, when it writes to stdout, writes to the real one. Called
///		once, by the App monitor's init, before Python starts
///	@returns
///		Error when a descriptor or pipe could not be made; the streams are
///		then left as they were
//-----------------------------------------------------------------------------
Error install() noexcept;

//-----------------------------------------------------------------------------
/// @details
///		Wait, at most boundMs, until everything written to fd 1 and fd 2
///		so far is written on, an unfinished line ended: the exit frame
///		then follows the node output before it. Nothing when the sink is
///		not installed
//-----------------------------------------------------------------------------
void drain(uint32_t boundMs) noexcept;

//-----------------------------------------------------------------------------
/// @details
///		Stop the readers writing on, under the console lock: called after
///		the bounded drain and before the exit frame, so no node output
///		reaches stdout after it. What is written later is dropped
//-----------------------------------------------------------------------------
void close() noexcept;

//-----------------------------------------------------------------------------
/// @details
///		Before an exit frame, and at an end with none (a Java run turns it
///		off): what the C runtime holds is flushed and everything written is
///		drained, both within one bound of boundMs. The flush runs on a
///		thread of its own, so a flush blocked on a full pipe is left there
///		and the drain gets what is left of the time. Nothing once
///		close() has run
//-----------------------------------------------------------------------------
void settle(uint32_t boundMs) noexcept;

//-----------------------------------------------------------------------------
/// @details
///		Point fd 1 and fd 2 at the null device: the readers write nothing
///		more, and a late writer never waits on them. No drain and no flush:
///		this runs after the exit frame, and nothing may delay the exit that
///		follows it (a flush could wait on a stalled writer's stream lock)
//-----------------------------------------------------------------------------
void uninstall() noexcept;

//-----------------------------------------------------------------------------
/// @details
///		Whether the sink is installed
//-----------------------------------------------------------------------------
bool installed() noexcept;

//-----------------------------------------------------------------------------
/// @details
///		The private FILE* bound to the real stdout for monitor protocol
///		frames (App::outputTag), or nullptr before install(). Stays on real
///		stdout even when --log.file redirects normal logs to a file.
//-----------------------------------------------------------------------------
FILE *protocolStream() noexcept;

#if ROCKETRIDE_PLAT_WIN
//-----------------------------------------------------------------------------
/// @details
///		_dup2(src, target), keeping open the handle target held. _dup2
///		closes it, and code that cached it (a module with its own C runtime,
///		GetStdHandle called before the move) would then write into a closed
///		handle, or into the next object given its value. The kept
///		handle is no longer inherited by children. Under a debugger the
///		handle is closed, as _dup2 does
///	@returns
///		Whether the move was made
//-----------------------------------------------------------------------------
bool moveKeeping(int src, int target) noexcept;
#endif

namespace testing {

//-----------------------------------------------------------------------------
/// @details
///		For the tests: hook runs at the start of every batch a reader
///		writes on (nullptr for none), so a test can hold a reader in its
///		write as a real stream read slowly does
//-----------------------------------------------------------------------------
void setForwardHook(void (*hook)()) noexcept;

//-----------------------------------------------------------------------------
/// @details
///		For the tests: start a reader of its own, as the sink's stderr
///		reader, writing what it reads on to realFd
///	@returns
///		The write end of its pipe (what node output would be written to),
///		or -1 when it could not be started
//-----------------------------------------------------------------------------
int startReader(int realFd) noexcept;

}  // namespace testing

}  // namespace sink
}  // namespace rocketride::monitor
