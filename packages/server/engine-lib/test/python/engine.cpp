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

#include <pybind11/embed.h>

#include "test.h"

namespace py = pybind11;

TEST_CASE("python::config") {
    auto rootDir = application::execDir();
    auto extensionDir = application::projectDir() ? application::projectDir() / "extension" : "";
    auto packagesDir = application::projectDir() ? application::projectDir() / "packages" : "";
    auto nodesDir = application::projectDir() ? application::projectDir() / "nodes" : "";

    const auto python = localfcn()->Error {
        py::module_ sys = py::module_::import("sys");
        REQUIRE(rootDir == file::Path(sys.attr("prefix").cast<std::string>()));
        REQUIRE(rootDir == file::Path(sys.attr("exec_prefix").cast<std::string>()));
        REQUIRE(rootDir.isParentOf(file::Path(sys.attr("executable").cast<std::string>())));
        REQUIRE(rootDir == file::Path(sys.attr("base_prefix").cast<std::string>()));
        REQUIRE(rootDir == file::Path(sys.attr("base_exec_prefix").cast<std::string>()));
        REQUIRE(rootDir.isParentOf(file::Path(sys.attr("_base_executable").cast<std::string>())));
        return {};
    };

    REQUIRE_NO_ERROR(callPython(python));
}

TEST_CASE("python::utf8_mode") {
    // The engine's Python runs in UTF-8 mode on every platform: file names,
    // an open() without an encoding, text pipes and the standard streams
    const auto python = localfcn()->Error {
        py::module_ sys = py::module_::import("sys");
        py::module_ locale = py::module_::import("locale");
        REQUIRE(sys.attr("flags").attr("utf8_mode").cast<int>() == 1);
        REQUIRE(sys.attr("getfilesystemencoding")().cast<std::string>() ==
                "utf-8");
        REQUIRE(
            locale.attr("getpreferredencoding")(false).cast<std::string>() ==
            "utf-8");

        // The behaviour that moves on Windows: an open() with no encoding
        // writes and reads UTF-8, here under a non-ASCII file name too
        py::exec(R"(
import os
import tempfile

text = 'café 日本 \U0001f600'
handle, path = tempfile.mkstemp(suffix='-café.txt')
os.close(handle)
try:
    with open(path, 'w') as written:
        written.write(text)
    with open(path, 'rb') as raw:
        on_disk = raw.read()
    with open(path) as read:
        back = read.read()
finally:
    os.unlink(path)
assert on_disk == text.encode('utf-8'), on_disk
assert back == text, back
)");
        return {};
    };

    REQUIRE_NO_ERROR(callPython(python));
}

TEST_CASE("python::webhook") {
    REQUIRE_NO_ERROR(engine::python::loadModule("nodes.webhook", true));
}

TEST_CASE("python::isCancelled observes native cancellation") {
    const auto python = localfcn()->Error {
        auto isCancelled = py::module_::import("rocketlib").attr("isCancelled");
        REQUIRE_FALSE(isCancelled().cast<bool>());

        // Set just the flag: globalCancel() also arms a process-exit failsafe.
        // Restore it on every exit so other tests are not cancelled.
        util::Guard cancelScope{
            [&] { ap::async::globalCancelFlag() = true; },
            [&] { ap::async::globalCancelFlag() = false; }};
        REQUIRE(isCancelled().cast<bool>());
        return {};
    };

    REQUIRE_NO_ERROR(callPython(python));
    REQUIRE_FALSE(ap::async::cancelled());
}

TEST_CASE("python::an error keeps its location after the next exception") {
    // Same-length names: a location that views the shared exception
    // buffers would read the second name in place of the first
    const auto first = callPython(localfcn()->Error {
        py::exec("def first_fn():\n    raise ValueError('a')\nfirst_fn()\n");
        return {};
    });
    const auto second = callPython(localfcn()->Error {
        py::exec("def other_fn():\n    raise ValueError('b')\nother_fn()\n");
        return {};
    });

    REQUIRE(first.location().function() == "first_fn");
    REQUIRE(second.location().function() == "other_fn");
}
