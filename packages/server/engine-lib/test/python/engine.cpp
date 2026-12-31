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

#include <chrono>
#include <future>
#include <string>
#include <thread>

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

TEST_CASE("python::a thread's first call lives through a failed import of sys") {
    // As while Python shuts down: setupDebug is noexcept, so an import that
    // raised past it ended the process
    REQUIRE_NO_ERROR(callPython(localfcn()->Error {
        py::exec(R"(
import _thread
import builtins

_rr_import = builtins.__import__
_rr_owner = _thread.get_ident()
_rr_refused = []

def _rr_refuse(name, *args, **kwargs):
    if name == 'sys' and _thread.get_ident() != _rr_owner:
        _rr_refused.append(name)
        raise ImportError('no sys: Python is shutting down')
    return _rr_import(name, *args, **kwargs)

builtins.__import__ = _rr_refuse
)");
        return {};
    }));
    util::Guard restore{[] {}, [] {
                            (void)callPython(localfcn()->Error {
                                py::exec("builtins.__import__ = _rr_import");
                                return {};
                            });
                        }};

    // The first call of a fresh thread is the one that sets it up
    Error ccode;
    bool called = false;
    std::thread worker([&] {
        ccode = callPython(localfcn()->Error {
            called = true;
            return {};
        });
    });
    worker.join();
    REQUIRE_NO_ERROR(ccode);
    REQUIRE(called);

    size_t refused = 0;
    REQUIRE_NO_ERROR(callPython(localfcn()->Error {
        refused = py::len(py::module_::import("__main__").attr("_rr_refused"));
        return {};
    }));
    REQUIRE(refused > 0);
}

TEST_CASE("python::an error keeps its location after the next exception") {
    // Same-length names: a location that views memory the next exception
    // reuses would read the second name in place of the first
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

TEST_CASE("python::an error never takes its location from another thread") {
    // The first error's traceback gives no location, and while it is read a
    // second thread goes through a Python error of its own from start to end
    bool raises = false;
    SECTION("the traceback cannot be read") { raises = true; }
    SECTION("the traceback is empty") { raises = false; }

    const auto raise = [](const std::string &name) {
        return callPython(localfcn()->Error {
            py::exec("def " + name + "():\n    raise ValueError('" + name +
                     "')\n" + name + "()\n");
            return {};
        });
    };

    // Written and read on this thread only
    Error second;
    bool finished = false;

    py::object extractTb;
    util::Guard restorePython{
        [&] {
            engine::python::LockPython lock;
            auto traceback = py::module_::import("traceback");
            extractTb = traceback.attr("extract_tb");
            traceback.attr("extract_tb") = py::cpp_function(
                [&, extractTb, firstThread = std::this_thread::get_id()](
                    py::args args, py::kwargs kwargs) -> py::object {
                    if (std::this_thread::get_id() != firstThread)
                        return extractTb(*args, **kwargs);
                    {
                        engine::python::UnlockPython unlock;
                        std::packaged_task<Error()> task(
                            [raise] { return raise("other_fn"); });
                        auto result = task.get_future();
                        std::thread thread(std::move(task));

                        // Bounded: a thread stuck without the GIL fails the
                        // run instead of hanging it
                        finished = result.wait_for(std::chrono::seconds(60)) ==
                                   std::future_status::ready;
                        if (finished) {
                            thread.join();
                            second = result.get();
                        } else
                            thread.detach();
                    }
                    if (raises)
                        throw py::value_error("the traceback cannot be read");
                    return py::list();
                });
        },
        [&] {
            engine::python::LockPython lock;
            if (extractTb)
                py::module_::import("traceback").attr("extract_tb") = extractTb;
            extractTb = {};
        }};

    const auto first = raise("first_fn");

    REQUIRE(finished);
    REQUIRE(second.message() == "other_fn");
    REQUIRE(second.location().fileName() == "<string>");
    REQUIRE(second.location().function() == "other_fn");
    REQUIRE(second.location().line() > 0);

    REQUIRE(first.message() == "first_fn");
    CHECK(first.location().fileName() == "<Unknown>");
    CHECK(first.location().function() == "<Unknown>");
    CHECK(first.location().line() == -1);
}

TEST_CASE("python::an exception that cannot be read is still reported") {
    // Reading these exceptions raises a second error inside the noexcept
    // handler; each must come back as an error, not end the process
    auto raise = [](const char *code) {
        return callPython(localfcn()->Error {
            py::exec(code);
            return {};
        });
    };

    // Each raises from a function, so the traceback gives a real location
    auto check = [](const Error &ccode, const char *type) {
        REQUIRE(ccode == Ec::Exception);
        const std::string message =
            std::string("The Python exception ") + type + " could not be read";
        REQUIRE(ccode.message() == message.c_str());
        REQUIRE(ccode.location().function() == "fail");
        REQUIRE(ccode.location().line() > 0);
    };

    SECTION("its __str__ raises") {
        check(raise("class BadStr(Exception):\n"
                    "    def __str__(self):\n"
                    "        raise RuntimeError('broken __str__')\n"
                    "def fail():\n"
                    "    raise BadStr()\n"
                    "fail()\n"),
              "BadStr");
    }

    SECTION("a formatted exception's code is not a number") {
        check(raise("def fail():\n"
                    "    e = Exception('formatted')\n"
                    "    setattr(e, '__formatted', True)\n"
                    "    e.code = 'not a number'\n"
                    "    raise e\n"
                    "fail()\n"),
              "Exception");
    }

    SECTION("an APERR's ec is not a number") {
        check(raise("class APERR(Exception):\n"
                    "    ec = 'not a number'\n"
                    "def fail():\n"
                    "    raise APERR()\n"
                    "fail()\n"),
              "APERR");
    }

    // No Python error is left set, and the interpreter is still usable
    REQUIRE_NO_ERROR(callPython(localfcn()->Error {
        REQUIRE(PyErr_Occurred() == nullptr);
        py::exec("x = 1\n");
        return {};
    }));
}

TEST_CASE("python::an error code outside Ec fails only the call") {
    // An APERR's ec, or a formatted exception's code, that is a number but
    // not an Ec used to be kept as it was, and printing the error then read
    // past the table of Ec names. It is reported as Ec::Exception, with the
    // message it carried
    auto raise = [](const char *code) {
        return callPython(localfcn()->Error {
            py::exec(code);
            return {};
        });
    };

    // The crash was in printing the error, so each result is rendered too
    auto check = [](const Error &ccode, Ec expected) {
        REQUIRE(ccode == expected);
        REQUIRE(ccode.message() == "kept message");
        REQUIRE(_ts(ccode).contains("kept message"));
    };

    const std::string aperr = "class APERR(Exception):\n"
                              "    def __init__(self, ec, msg):\n"
                              "        self.ec = ec\n"
                              "        self.msg = msg\n"
                              "def fail():\n"
                              "    raise APERR(%s, 'kept message')\n"
                              "fail()\n";
    const std::string formatted = "def fail():\n"
                                  "    e = Exception('formatted')\n"
                                  "    setattr(e, '__formatted', True)\n"
                                  "    e.code = %s\n"
                                  "    e.message = 'kept message'\n"
                                  "    e.filename = 'f.py'\n"
                                  "    e.function = 'fn'\n"
                                  "    e.line = 7\n"
                                  "    raise e\n"
                                  "fail()\n";
    auto with = [](std::string code, const char *value) {
        code.replace(code.find("%s"), 2, value);
        return code;
    };

    SECTION("an APERR's ec is above the last Ec") {
        check(raise(with(aperr, "500").c_str()), Ec::Exception);
    }

    SECTION("an APERR's ec is negative") {
        check(raise(with(aperr, "-1").c_str()), Ec::Exception);
    }

    SECTION("a formatted exception's code is above the last Ec") {
        check(raise(with(formatted, "500").c_str()), Ec::Exception);
    }

    SECTION("a code that is an Ec is kept") {
        check(raise(with(aperr, "7").c_str()), Ec::Cancelled);
        check(raise(with(formatted, "7").c_str()), Ec::Cancelled);
    }

    // No Python error is left set, and the interpreter is still usable
    REQUIRE_NO_ERROR(callPython(localfcn()->Error {
        REQUIRE(PyErr_Occurred() == nullptr);
        py::exec("x = 1\n");
        return {};
    }));
}

TEST_CASE("python::stripRetiredPythonOpts") {
    SECTION("strips --node_path=<dir> and --node_path= before script") {
        bool warn = false;
        const auto out = engine::python::stripRetiredPythonOpts(
            {"./engine", "--node_path=/tmp/custom", "./ai/eaas.py", "--help"},
            warn);
        REQUIRE(warn);
        REQUIRE(out ==
                std::vector<Text>{"./engine", "./ai/eaas.py", "--help"});

        const auto emptyVal = engine::python::stripRetiredPythonOpts(
            {"./engine", "--node_path=", "./ai/eaas.py", "--help"}, warn);
        REQUIRE(warn);
        REQUIRE(emptyVal ==
                std::vector<Text>{"./engine", "./ai/eaas.py", "--help"});
    }

    SECTION("strips space-separated --node_path <dir> before script and -c") {
        bool warn = false;
        const auto out = engine::python::stripRetiredPythonOpts(
            {"./engine", "--node_path", "/tmp/custom", "./ai/eaas.py",
             "--help"},
            warn);
        REQUIRE(warn);
        REQUIRE(out ==
                std::vector<Text>{"./engine", "./ai/eaas.py", "--help"});

        const auto withC = engine::python::stripRetiredPythonOpts(
            {"./engine", "-W", "ignore", "--node_path", "/tmp/custom", "-c",
             "print(1)"},
            warn);
        REQUIRE(warn);
        REQUIRE(withC == std::vector<Text>{"./engine", "-W", "ignore", "-c",
                                           "print(1)"});
    }

    SECTION("preserves --check-hash-based-pycs value while stripping --node_path") {
        bool warn = false;
        const auto spaced = engine::python::stripRetiredPythonOpts(
            {"./engine", "--check-hash-based-pycs", "always",
             "--node_path=/tmp/custom", "script.py"},
            warn);
        REQUIRE(warn);
        REQUIRE(spaced == std::vector<Text>{"./engine",
                                            "--check-hash-based-pycs", "always",
                                            "script.py"});

        const auto equals = engine::python::stripRetiredPythonOpts(
            {"./engine", "--check-hash-based-pycs=always",
             "--node_path=/tmp/custom", "script.py"},
            warn);
        REQUIRE(warn);
        REQUIRE(equals == std::vector<Text>{"./engine",
                                            "--check-hash-based-pycs=always",
                                            "script.py"});

        const auto dangling = engine::python::stripRetiredPythonOpts(
            {"./engine", "--check-hash-based-pycs"}, warn);
        REQUIRE_FALSE(warn);
        REQUIRE(dangling ==
                std::vector<Text>{"./engine", "--check-hash-based-pycs"});
    }

    SECTION("does not swallow script if --node_path has no value") {
        bool warn = false;
        const auto out = engine::python::stripRetiredPythonOpts(
            {"./engine", "--node_path", "./ai/eaas.py", "--help"}, warn);
        REQUIRE(warn);
        REQUIRE(out ==
                std::vector<Text>{"./engine", "./ai/eaas.py", "--help"});
    }

    SECTION("preserves --node_path verbatim after script or -c") {
        bool warn = false;
        const std::vector<Text> afterScript{"./engine", "./ai/eaas.py",
                                            "--node_path=/tmp/custom",
                                            "--help"};
        REQUIRE(engine::python::stripRetiredPythonOpts(afterScript, warn) ==
                afterScript);
        REQUIRE_FALSE(warn);

        const std::vector<Text> afterC{"./engine", "-c", "import sys",
                                       "--node_path=/tmp/custom"};
        REQUIRE(engine::python::stripRetiredPythonOpts(afterC, warn) == afterC);
        REQUIRE_FALSE(warn);
    }
}

TEST_CASE("python::nodesSourceDirNotNamedNodes") {
    const auto base = testPath() / "nodes-nonstandard-dir";
    const auto mySources = base / "mysources";
    const auto siblingNodes = base / "nodes";
    const auto myNode = mySources / "fx_ns_probe";
    const auto siblingNode = siblingNodes / "fx_ns_probe";
    const auto siblingOnly = siblingNodes / "fx_sibling_only";

    REQUIRE_NO_ERROR(file::mkdir(myNode));
    REQUIRE_NO_ERROR(file::mkdir(siblingNode));
    REQUIRE_NO_ERROR(file::mkdir(siblingOnly));
    REQUIRE_NO_ERROR(file::put(myNode / "__init__.py", ""_tv));
    REQUIRE_NO_ERROR(
        file::put(myNode / "IInstance.py", "WHO = 'mysources'\n"_tv));
    REQUIRE_NO_ERROR(file::put(siblingNode / "__init__.py", ""_tv));
    REQUIRE_NO_ERROR(
        file::put(siblingNode / "IInstance.py", "WHO = 'sibling'\n"_tv));
    REQUIRE_NO_ERROR(file::put(siblingOnly / "__init__.py", ""_tv));

    // Save sys.meta_path, sys.path, and any existing nodes* entries inside
    // util::Guard enter/exit so teardown always releases handles under the GIL
    py::object savedMetaPath;
    py::object savedPath;
    py::object savedModules;
    util::Guard restorePython{
        [&] {
            engine::python::LockPython lock;
            auto sys = py::module_::import("sys");
            savedMetaPath = sys.attr("meta_path").attr("copy")();
            savedPath = sys.attr("path").attr("copy")();
            py::dict modsCopy;
            auto mods = sys.attr("modules");
            py::list keys = py::list(mods.attr("keys")());
            for (auto key : keys) {
                const auto name = py::cast<std::string>(key);
                if (name == "nodes" || name.rfind("nodes.", 0) == 0) {
                    modsCopy[key] = mods.attr("pop")(key);
                }
            }
            savedModules = modsCopy;
        },
        [&] {
            engine::python::LockPython lock;
            auto sys = py::module_::import("sys");
            if (savedMetaPath) {
                sys.attr("meta_path").attr("clear")();
                sys.attr("meta_path").attr("extend")(savedMetaPath);
            }
            if (savedPath) {
                sys.attr("path").attr("clear")();
                sys.attr("path").attr("extend")(savedPath);
            }
            if (savedModules) {
                auto mods = sys.attr("modules");
                py::list keys = py::list(mods.attr("keys")());
                for (auto key : keys) {
                    const auto name = py::cast<std::string>(key);
                    if (name == "nodes" || name.rfind("nodes.", 0) == 0)
                        mods.attr("pop")(key);
                }
                for (auto item : py::cast<py::dict>(savedModules))
                    mods[item.first] = item.second;
            }
            savedMetaPath = {};
            savedPath = {};
            savedModules = {};
            py::module_::import("importlib").attr("invalidate_caches")();
        }};

    REQUIRE_NO_ERROR(engine::python::registerNodesSourceFinder(mySources));

    REQUIRE_NO_ERROR(callPython(localfcn()->Error {
        auto importlib = py::module_::import("importlib");
        auto importlibUtil = py::module_::import("importlib.util");
        importlib.attr("invalidate_caches")();

        // Imports from mysources, never from the sibling nodes/ folder
        auto mod = importlib.attr("import_module")("nodes.fx_ns_probe.IInstance");
        REQUIRE(py::cast<std::string>(mod.attr("WHO")) == "mysources");

        // A node that exists ONLY in the sibling nodes/ folder is not visible
        REQUIRE(importlibUtil.attr("find_spec")("nodes.fx_sibling_only")
                    .is_none());

        // importlib.resources.files('nodes') works with _NodesNamespacePath
        auto resFiles =
            py::module_::import("importlib.resources").attr("files")("nodes");
        REQUIRE_FALSE(resFiles.is_none());

        // Parent directory (<base>) was NOT added to sys.path
        auto sys = py::module_::import("sys");
        auto pathlib = py::module_::import("pathlib");
        const auto resolvedBase = py::cast<std::string>(
            py::str(pathlib.attr("Path")(base.str().c_str()).attr("resolve")()));
        for (auto entry : sys.attr("path")) {
            const auto s = py::cast<std::string>(entry);
            REQUIRE(s != resolvedBase);
        }

        // Still falls back to installed nodes on sys.path (e.g. nodes.webhook)
        auto webhookSpec = importlibUtil.attr("find_spec")("nodes.webhook");
        REQUIRE_FALSE(webhookSpec.is_none());
        return {};
    }));
}
