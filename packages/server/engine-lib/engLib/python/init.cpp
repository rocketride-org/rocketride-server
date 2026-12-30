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
#include <atomic>
#include <chrono>
#include <climits>
#include <cstdlib>
#include <filesystem>
#include <memory>
#include <mutex>
#include <string>
#include <string_view>
#include <thread>
#include <unordered_set>
#ifdef _WIN32
#include <fcntl.h>  // for _O_RDONLY
#include <io.h>     // for _dup, _dup2, _open, _close, _fileno
#endif

namespace {
namespace py = pybind11;

//-------------------------------------------------------------------------
/// @details
///		Option to force into python mode
//-------------------------------------------------------------------------
static application::Opt ExecPython{"--python"};

//-------------------------------------------------------------------------
/// @details
///		This holds the generated configuration which will be active while
///		the python interpreter is active
//-------------------------------------------------------------------------
::PyConfig g_config;

//-------------------------------------------------------------------------
/// @details
///		This is saved away by the python executeArguments function
///		It is exclusvely used when executing in debug mode and dbgconn.py
///		calls executeArguments. Unfortunately, we cannot pack a detailed
///		error message engine => python => engine => so we save it away
///		eror
///------------------------------------------------------------------------
Error g_processCommandLineResults = {};

//-------------------------------------------------------------------------
/// @details
///		Stores the thread state between init/deinit
///------------------------------------------------------------------------
PyThreadState *g_threadState;

//-------------------------------------------------------------------------
/// @details
///		Have we completed initialization
//-------------------------------------------------------------------------
bool g_initialized = false;

//-------------------------------------------------------------------------
/// @details
///		Checks if an exception was raised on creates a ccode out it
//-------------------------------------------------------------------------
bool g_setupThreadDebugMessage = false;

//-------------------------------------------------------------------------
/// @details
///		Checks if an exception was raised on creates a ccode out it
///------------------------------------------------------------------------
Error checkStatus(::PyStatus status) {
    if (::PyStatus_Exception(status)) {
        LOG(Python, status.err_msg);
        return APERR(Ec::Python, status.err_msg);
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Pre-initializes Python in UTF-8 mode: file names, an open() without
///     an encoding, text subprocess pipes and the standard streams are
///     UTF-8 on every platform, whatever the process's locale. Without it,
///     the isolated configuration leaves Python in the C locale on Linux,
///     where the file system encoding is ASCII and no non-ASCII file name
///     can be used, and on the ANSI code page for text on Windows.
///
///     It must be the first Python call in the process (Py_DecodeLocale
///     already follows it) and runs once: init() is its only caller, and
///     engine::init() calls init() once. A failure stops the start; Python
///     is never left half configured.
///------------------------------------------------------------------------
Error preInitialize() {
    ::PyPreConfig preconfig;
    ::PyPreConfig_InitIsolatedConfig(&preconfig);
    preconfig.utf8_mode = 1;

    const auto status = ::Py_PreInitialize(&preconfig);
    if (::PyStatus_Exception(status))
        return APERRL(Python, Ec::Python,
                      "Python could not be set up to use UTF-8:",
                      status.err_msg ? status.err_msg : "no reason given");
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		After python has been initialized, add our search paths to the
///     beginning of the path list
///------------------------------------------------------------------------
Error setPaths() {
    // Setup our paths
    file::Path customNodesDir;

    auto python = localfcn()->Error {
        // Get our root directory to the python files1
        const auto root = engine::python::rootDir();

        // Create our array of paths
        //
        // We are removing the direct search into the ai and nodes
        // paths since we really want to force full path resolution. If
        // we leave these, it will allow a module to be loaded as
        //
        //		from ai.common.schema import ...
        //		from common.schema import ...
        //
        // This causes real problems in python since they will be loaded
        // as two distinct modules, when they actually should be the
        // same module
        std::vector<file::Path> paths;

        if (const auto &projectDir = application::projectDir()) {
            // The server's own tree: the rocketride-server submodule's in a
            // super module that holds the rr server repo, else the project's
            const auto serverDir = application::serverSourceDir(projectDir);
            // If we are running in submodule mode
            if (serverDir != projectDir) {
                // We will target the extension/src directory which is how we can
                // extend the base server
                auto target = projectDir / "extension/src";
                if (file::exists(target))
                    paths.push_back(target);
            }

            // Add the normal dev paths, in the submodule when there is one
            paths.push_back(serverDir / "packages/rocketlib/lib");
            paths.push_back(serverDir / "packages/client-python/src");
            paths.push_back(serverDir / "packages/ai/src");

            if (_allOf(paths, file::exists)) {
                // We found all the paths, we are in dev mode
                LOG(Python, "Python development path:", projectDir);
            } else {
                // Clear out the paths since we didn't find them all
                paths.clear();
            }
        }

        if (paths.empty()) LOG(Python, "Python production path:", root);

        // The node sources an engine is started with (--nodes=<folder>): a
        // node imports as nodes.<name>. When the folder itself is named
        // "nodes", its parent goes on sys.path (the normal PEP 420 namespace
        // layout). When it has any other name, pushing its parent would
        // import a sibling <parent>/nodes/ or fail, so register a meta_path
        // finder mapping the "nodes" namespace package directly to it.
        if (const auto nodes = application::nodesSourceDir()) {
            LOG(Python, "Python node sources:", nodes);
            if (Text{nodes.fileName()} == "nodes") {
                paths.push_back(nodes.parent());
            } else {
                customNodesDir = nodes;
            }
        }

        // The production path, last in every build: it holds the installed
        // nodes (root/nodes). `nodes` is a namespace package, so a node the
        // node sources hold is imported from there and any other one from
        // the folder a run installed it into. In dev mode the ai and
        // rocketlib copies under root are never reached, the sources being
        // ahead of them
        paths.push_back(root);

        // Access Python's sys.path
        py::object sys = py::module_::import("sys");
        py::list sys_path = sys.attr("path");

        // Import the pathlib module
        py::object pathlib = py::module_::import("pathlib");
        py::object createPath = pathlib.attr("Path");

        // Iterate over paths in reverse order to maintain order at the
        // beginning of the list
        for (auto it = paths.rbegin(); it != paths.rend(); ++it) {
            try {
                // Convert the path to a string
                const std::string path = it->str().c_str();

                // Create a python path string
                const auto path_python_string = py::str(path);

                // Convert the resolved path back to a string
                py::object path_python = createPath(path_python_string);

                // Get the resolved path
                py::object resolved_path = path_python.attr("resolve")();

                // Check if the path exists as a std::filesystem::path
                std::filesystem::path std_path =
                    resolved_path.attr("as_posix")().cast<std::string>();
                if (std::filesystem::exists(std_path)) {
                    // Insert the resolved path at the beginning of sys.path
                    sys_path.insert(0, py::str(resolved_path));
                }
            } catch (std::exception &e) {
                LOG(Python, "Warning: Could not add path", *it, e);
            }
        }

        return {};
    };

    // Call it
    if (auto ccode = callPython(python)) return ccode;
    if (customNodesDir)
        return engine::python::registerNodesSourceFinder(customNodesDir);
    return {};
}

//---------------------------------------------------------------------
/// @details
///		Store this away so we don't lose it
//---------------------------------------------------------------------
void setProcessCommandLineResults(Error &ccode) noexcept {
    LOG(Python, "Setting command line results=", ccode);
    g_processCommandLineResults = ccode;
}

//-------------------------------------------------------------------------
/// @details
///		Setup the python configuration for our embedded environment
///------------------------------------------------------------------------
Error setConfig(int argc, wchar_t **argv) {
    Text path;

    // Get our root directory to the python files
    const auto root = engine::python::rootDir();

    // Initialize the isolated config
    ::PyConfig_InitIsolatedConfig(&g_config);

    // Parse the argv we set
    g_config.parse_argv = 1;

    // Disable Python stdio buffering so print() output reaches piped
    // stdout immediately (e.g. when spawned by VS Code with stdio: 'pipe')
    g_config.buffered_stdio = 0;

    // Setup the arguments
    if (auto ccode = checkStatus(::PyConfig_SetArgv(&g_config, argc, argv)))
        return ccode;

    // Setup our home dir before processing arguments
    path = _cast<Text>(root.plat(false));
    if (auto ccode = checkStatus(::PyConfig_SetString(
            &g_config, &g_config.home, _cast<const wchar_t *>(path))))
        return ccode;

    // Process the arguments
    if (auto ccode = checkStatus(::PyConfig_Read(&g_config))) return ccode;

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Release the config as we are done with it
///------------------------------------------------------------------------
Error clearConfig() {
    ::PyConfig_Clear(&g_config);
    return {};
}
}  // namespace

namespace engine::python {
namespace py = pybind11;
using namespace pybind11::literals;

// This is used by the GIL locking mechanism
bool &threadStateRef() noexcept {
    thread_local bool ref = false;
    return ref;
}

// These are debugger support variables
thread_local bool tls_debug_attached = false;
thread_local int tls_debug_processed = 0;
thread_local bool tls_thread_named = false;

// Guards one-time profiler registration per thread
thread_local bool tls_profiler_checked = false;

//---------------------------------------------------------------------
/// @details
///		Force a garbage collect
//---------------------------------------------------------------------
void collect() {
    // Ensure the Python interpreter is initialized
    engine::python::LockPython lock;

    // Import the gc module and run a manual garbage collection
    py::module gc = py::module::import("gc");

    // Force garbage collection
    gc.attr("collect")();
}

//---------------------------------------------------------------------
/// @details
///		Store this away so we don't lose it
//---------------------------------------------------------------------
void setProcessCommandLineResults(Error &ccode) noexcept {
    LOG(Python, "Setting command line results=", ccode);
    g_processCommandLineResults = ccode;
}

//---------------------------------------------------------------------
/// @details
///		Sets up the calling thread for debugging if python debug is
///		enabled. This MUST by called while the GIL is locked
///--------------------------------------------------------------------
void setupDebug() noexcept {
    // If the debugger is not attached
    if (!tls_debug_attached) {
        // If we have already tried to setup at least 5 times, done. This occurs
        // since we need to call into python a few times before debugpy is
        // actually loaded
        if (tls_debug_processed < 5) {
            // One more attempt
            tls_debug_processed++;

            try {
                // Check what debugging modules are available. Inside the try:
                // while Python shuts down this import can fail too
                auto sys_modules = py::module_::import("sys").attr("modules");

                // If debugpy is loaded, we can attach to it
                if (sys_modules.contains("debugpy")) {
                    // Get the module
                    auto debugPy = py::module_::import("debugpy");

                    // Get the attach function and call it
                    auto attach = debugPy.attr("debug_this_thread")();

                    // Say we are now attached
                    tls_debug_attached = true;
                    LOG(Python, "Debugger attached to debugpy");
                }
            } catch (const py::error_already_set &e) {
                LOG(Python,
                    "Debugging not available or is not yet attached: {}",
                    e.what());
            } catch (...) {
                LOG(Python, "Error setting attaching to debugpy");
            }
        }
    }

    // Give the thread one name on both sides, if not done yet
    syncThreadName();
}

//---------------------------------------------------------------------
/// @details
///		Gives the calling thread one name in the engine and in Python,
///		once per thread.  Whoever started the thread named it: the
///		engine its own threads, Python its own (asyncio_0 and the like).
///		Each side knows a thread it did not start only by a placeholder,
///		the engine by ThreadApi::ExternalName and Python by a
///		_DummyThread's "Dummy-N", and takes the other side's name.
///
///		Called when the engine calls into Python (setupDebug) and when
///		Python calls into the engine (UnlockPython), so the name is
///		settled before either side logs or profiles the thread.  This
///		MUST be called while the GIL is locked
///--------------------------------------------------------------------
void syncThreadName() noexcept {
    // Only attempt this once per thread
    if (tls_thread_named)
        return;
    tls_thread_named = true;

    try {
        // Get the callers thread in python
        py::module threading = py::module::import("threading");
        py::object currentThread = threading.attr("current_thread")();

        // Python started this thread and named it: the engine takes that
        // name, unless it has a real one of its own (the main thread)
        if (!py::isinstance(currentThread, threading.attr("_DummyThread"))) {
            std::string name =
                py::cast<std::string>(currentThread.attr("name"));

            // A context made now is born with the name; one made earlier
            // holds only the placeholder
            auto ctx = ap::async::ThreadApi::thisCtx(name);
            if (ctx->name() == ap::async::ThreadApi::ExternalName)
                ctx->setName(ap::TextView{name});

            if (ctx->name() == ap::TextView{name}) {
                LOG(Python, "Engine thread name taken from Python:", name);
                return;
            }
        }

        // Python knows this thread only as Dummy-N: it takes the engine's
        std::string name = std::string(ap::async::getCurrentThreadName());
        LOG(Python, "Updating thread name to", name);
        currentThread.attr("name") = name;
    } catch (const py::error_already_set &e) {
        LOG(Python, "Python error during set thread name {}", e.what());
    } catch (...) {
        LOG(Python, "Error setting up thread name");
    }
}

//---------------------------------------------------------------------
/// @details
///		Registers the calling thread with the Python profiler if a
///		profiling session is active. yappi hooks a thread either at
///		start(), which sweeps the thread states existing at that moment,
///		or through threading.Thread's bootstrap; a worker thread whose
///		PyThreadState is created mid-session matches neither, so
///		everything it runs would be invisible.
///
///		Once per thread is sufficient ONLY because LockPython's
///		unbalanced inc_ref() pins the thread state for the process
///		lifetime -- see lock.hpp:42-45. A thread that finds no session
///		is swept up by any later start().
///
///		The guard is set once an attempt was made; the paths that skip
///		the attempt leave it unset so a later call retries.
///
///		This MUST be called while the GIL is locked, and AFTER
///		setupDebug(): that names the thread in threading._active, which
///		is where yappi resolves context names from.
///--------------------------------------------------------------------
void setupProfiler() noexcept {
    // Only ever attempt this once per thread
    if (tls_profiler_checked)
        return;

    try {
        // If the manager was never imported no session can exist, and
        // checking sys.modules avoids triggering an import here
        auto sys_modules = py::module_::import("sys").attr("modules");
        if (!sys_modules.contains("ai.common.cprofile_manager"))
            return;

        // Register with the active session; a no-op when none is running
        auto mgr = py::module_::import("ai.common.cprofile_manager");
        mgr.attr("profiler").attr("register_current_thread")();

        // On the attempt, not on the returned bool: false only means "no
        // session", and this thread is pinned, so start() will sweep it up.
        // Gating on it would take the manager lock on every call from here on
        tls_profiler_checked = true;
    } catch (const py::error_already_set &e) {
        LOG(Python, "Python error during profiler registration {}", e.what());
    } catch (...) {
        // Profiling support must never break an engine->Python call
        LOG(Python, "Error registering thread with the profiler");
    }
}

//---------------------------------------------------------------------
/// @details
///		This function will determine if the command line given is
///		directed to python or not. To do this, we look at all the
///		parameters up until the, optional, -- argument, which is
///		used to pass additional options to the engine
//---------------------------------------------------------------------
bool isPython() noexcept {
    // If --python was specified, forces into python mode
    if (ExecPython) return true;

    // Get the  arguments
    auto args = application::args();

    // Output the command arguments
    LOG(Python, args);

    // Loop through the arguments, the first being the program name
    // which can be ignored
    for (auto index = 1; index < args.size(); index++) {
        // Get the argument
        auto &arg = args[index];

        // Stop on --
        if (arg == "--") break;

        // It is not an option, check if it is a .py, it is a module
        // specifier, or we are running python code directly, we have python!
        if (arg.endsWith(".py")) {
            LOG(Python, "Python program recognized, starting as python");
            return true;
        }

        // It is not an option, check if it is a .py, it is a module
        // specifier, or we are running python code directly, we have python!
        if (arg == "-c") {
            LOG(Python, "Python string recognized, starting as python");
            return true;
        }

        // It is not an option, check if it is a .py, it is a module
        // specifier, or we are running python code directly, we have python!
        if (arg == "-m" || arg == "-Im") {
            LOG(Python, "Python module recognized, starting as python");
            return true;
        }

        // Lets see if it is a module
        file::Path argpath{arg};

        // Remove any /./ or /../ sequences
        file::Path module = argpath.resolve();

        // If it has an __init__.py, it is a module, hence python!
        if (file::exists(module / "__init__.py")) {
            LOG(Python, "Python module specified, starting as python");
            return true;
        }
    }

    // We didn't recognize this as a python command line
    LOG(Python, "Python startup not recognized");
    return false;
}

//---------------------------------------------------------------------
/// @details
///		Strips retired C++ engine options (such as 3.6's --node_path) from
///		CPython's interpreter-option prefix before the script / -c / -m
///		target, leaving all arguments after the script untouched so
///		eaas.py still handles --node_path when passed after ./ai/eaas.py.
//---------------------------------------------------------------------
std::vector<Text> stripRetiredPythonOpts(const std::vector<Text> &args,
                                         bool &warnNodePath) {
    warnNodePath = false;
    std::vector<Text> out;
    out.reserve(args.size());
    if (args.empty()) return out;

    out.push_back(args[0]);

    for (size_t index = 1; index < args.size(); ++index) {
        const Text &arg = args[index];

        if (arg.startsWith("--node_path=") || arg == "--node_path") {
            warnNodePath = true;
            if (arg == "--node_path" && index + 1 < args.size()) {
                const Text &next = args[index + 1];
                if (!next.startsWith("-") && !next.endsWith(".py")) ++index;
            }
            continue;
        }

        if (arg == "-W" || arg == "-X" || arg == "--check-hash-based-pycs") {
            out.push_back(arg);
            if (index + 1 < args.size()) out.push_back(args[++index]);
            continue;
        }

        if (arg == "-" || arg == "--" || !arg.startsWith("-") ||
            arg.startsWith("-c") || arg.startsWith("-m") ||
            arg.startsWith("-Im")) {
            for (; index < args.size(); ++index) out.push_back(args[index]);
            break;
        }

        out.push_back(arg);
    }

    return out;
}

//---------------------------------------------------------------------
/// @details
///		Registers a sys.meta_path finder that resolves the top-level
///		"nodes" namespace package from nodesDir first, followed by any
///		"<entry>/nodes" directories on sys.path (evaluated dynamically so
///		later sys.path additions are picked up after invalidate_caches).
///		Used when --nodes / RR_NODES points to a folder whose basename is
///		not "nodes", avoiding putting nodesDir.parent() onto sys.path.
//---------------------------------------------------------------------
Error registerNodesSourceFinder(const file::Path &nodesDir) noexcept {
    if (!nodesDir) return {};

    const auto python = localfcn()->Error {
        const std::string rawPath = nodesDir.str().c_str();
        py::object pathlib = py::module_::import("pathlib");
        const std::string resolved =
            py::str(pathlib.attr("Path")(rawPath).attr("resolve")());

        py::dict ns;
        ns["source_dir"] = py::str(resolved);
        py::exec(R"PY(
import importlib.machinery
import os
import sys

class _NodesNamespacePath:
    def __init__(self, source_dir):
        self._source_dir = source_dir

    def _entries(self):
        out = []
        seen = set()

        def _add(p):
            key = os.path.normcase(os.path.realpath(p))
            if key not in seen and os.path.isdir(p):
                seen.add(key)
                out.append(p)

        _add(self._source_dir)
        for entry in sys.path:
            if entry:
                _add(os.path.join(entry, 'nodes'))
        return out

    def __iter__(self):
        return iter(self._entries())

    def __len__(self):
        return len(self._entries())

    def __getitem__(self, index):
        return self._entries()[index]

    def __contains__(self, item):
        return item in self._entries()

    def __repr__(self):
        return f'_NodesNamespacePath({self._entries()!r})'

class _NodesSourceFinder:
    _rr_nodes_source_finder = True

    def __init__(self, source_dir):
        self._path = _NodesNamespacePath(source_dir)

    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'nodes' and path is None and self._path._entries():
            spec = importlib.machinery.ModuleSpec('nodes', None, is_package=True)
            spec.submodule_search_locations = self._path
            return spec
        return None

sys.meta_path[:] = [
    f for f in sys.meta_path if not getattr(f, '_rr_nodes_source_finder', False)
]
sys.meta_path.insert(0, _NodesSourceFinder(source_dir))
)PY",
                 ns);
        return {};
    };

    return callPython(python);
}

//---------------------------------------------------------------------
/// @details
///		Init method for initializing the RocketRide Python subsystem
///--------------------------------------------------------------------
Error init() noexcept {
    // Initialize the JVM
    LOG(Python, "Python init");

    // UTF-8 mode first: every later Python call, the argument decoding
    // below included, follows the pre-initialization's encoding
    if (auto ccode = preInitialize()) return ccode;

    // Get the original arguments
    auto args = application::args();
    const bool pythonMode = isPython();
    if (pythonMode) {
        bool warnNodePath = false;
        args = stripRetiredPythonOpts(args, warnNodePath);
        if (warnNodePath)
            LOG(Always,
                "Warning: --node_path is no longer read: use --nodes=<folder> "
                "or put a custom node in the engine's nodes/ directory");
    }

    // Wide characters we pass over to Py_Main
    wchar_t **argv = new wchar_t *[args.size()];
    int argc = 0;

    // If we are actually running a python script, then send all the parameters
    // to python. Otherwise, only send the executable name
    if (pythonMode) {
        // Loop through all the arguments that are left
        for (size_t index = 0; index < args.size(); index++) {
            // Get the arg
            auto arg = args[index];

            // Convert the argument
            argv[argc] = ::Py_DecodeLocale(arg, nullptr);
            if (argv[argc] == nullptr)
                return APERRL(Python, Ec::Python, "Unable to convert argument");

            // One more argument
            argc++;
        }
    } else if (!args.empty()) {
        // Get the executable name and save it
        argv[0] = ::Py_DecodeLocale(args[0], nullptr);
        if (argv[argc] == nullptr)
            return APERRL(Python, Ec::Python, "Unable to convert argument");

        // One more argument
        argc++;
    }

    // Setup the sys.path
    LOG(Python, "Python setting configuration");
    if (auto ccode = setConfig(argc, argv)) return ccode;

    // Initialize python
    if (auto ccode = checkStatus(::Py_InitializeFromConfig(&g_config)))
        return ccode;

    // The exit begins when the script's main has returned:
    // Py_RunMain finalizes Python before the engine writes its exit frame,
    // and that finalization's work (joining the script's non-daemon threads,
    // its atexit handlers, the C runtime's flush in call_ll_exitfuncs) can
    // write to fd 2 or wait on its lock. Py_FinalizeEx's first step calls
    // threading._shutdown, looked up when it is called, before any of that,
    // so the mark is set there: a wrapper set now marks the exit, then runs
    // the original. Should the wrap fail, an atexit hook (later: after the
    // threads are joined and the script's own handlers ran) is the fallback
    const auto mark = [] { engine::monitor::sink::exitBegun(); };

    // The same wrapper stops the idle sweep, whose thread calls into Python:
    // after the original, so the script's threads are done, and before the
    // finalization goes on. A child forked from this process runs the wrapper
    // too, but has no sweep thread to wait for
    const auto stopSweep = [owner = async::processId()] {
        if (async::processId() != owner)
            return;
        py::gil_scoped_release release;
        store::pythonBase::IPythonGlobalBase::stopSweep(std::chrono::seconds(
            store::pythonBase::CONST_IGLOBAL_STOP_SECONDS));
    };
    try {
        py::module_ threading = py::module_::import("threading");
        py::object original = threading.attr("_shutdown");
        threading.attr("_shutdown") =
            py::cpp_function([mark, stopSweep, original]() -> py::object {
                mark();
                // Also when the original raises
                util::Guard stop{[&] { stopSweep(); }};
                return original();
            });
    } catch (const py::error_already_set &e) {
        LOG(Python, "Warning: the exit hook falls back to atexit", e.what());
        try {
            py::module_::import("atexit").attr("register")(
                py::cpp_function([mark, stopSweep] {
                    mark();
                    stopSweep();
                }));
        } catch (const py::error_already_set &e2) {
            LOG(Python, "Warning: the exit hook could not be set up",
                e2.what());
        }
    }

    // Wrap os._exit under the output sink so Python hard exits flush
    // sys.stdout/sys.stderr and drain the in-process fd 1 / fd 2 pipes before
    // kernel _exit(2) kills the reader threads (R14-C11-02-b1).
    if (engine::monitor::sink::installed()) {
        try {
            py::module_ os = py::module_::import("os");
            py::object origExit = os.attr("_exit");
#if !ROCKETRIDE_PLAT_WIN
            const auto ownerPid = ::getpid();
#endif
            os.attr("_exit") = py::cpp_function(
                [origExit
#if !ROCKETRIDE_PLAT_WIN
                 ,
                 ownerPid
#endif
            ](py::object status) {
                    // Convert status through __index__ and validate C int range
                    // before exitBegun() so a caught TypeError/OverflowError
                    // never latches permanent exit mode.
                    py::object indexObj = py::reinterpret_steal<py::object>(
                        PyNumber_Index(status.ptr()));
                    if (!indexObj) throw py::error_already_set();

                    int overflow = 0;
                    const long longVal =
                        PyLong_AsLongAndOverflow(indexObj.ptr(), &overflow);
                    if (overflow != 0 || longVal < INT_MIN ||
                        longVal > INT_MAX) {
                        if (!PyErr_Occurred())
                            PyErr_SetString(
                                PyExc_OverflowError,
                                "Python int too large to convert to C int");
                        throw py::error_already_set();
                    }
                    if (longVal == -1 && PyErr_Occurred())
                        throw py::error_already_set();

                    const int exitCode = static_cast<int>(longVal);
                    bool sameProcess = true;
#if !ROCKETRIDE_PLAT_WIN
                    sameProcess = (::getpid() == ownerPid);
#endif
                    static thread_local bool settling = false;
                    if (sameProcess && !settling) {
                        settling = true;
                        util::Guard resetSettling{
                            [] {}, [&] { settling = false; }};
                        engine::monitor::sink::exitBegun();

                        // Flush sys.stdout and sys.stderr on detached threads
                        // under a bounded budget so a blocked stream lock or
                        // full pipe cannot prevent reaching hard exit.
                        constexpr uint32_t totalBudgetMs = 1000;
                        constexpr uint32_t flushBudgetMs = 500;
                        const auto start = std::chrono::steady_clock::now();
                        const auto totalUntil =
                            start + std::chrono::milliseconds(totalBudgetMs);
                        const auto flushUntil =
                            start + std::chrono::milliseconds(flushBudgetMs);

                        bool allFlushed = false;
                        {
                            py::gil_scoped_release release;
                            auto doneOut =
                                std::make_shared<std::atomic<bool>>(false);
                            auto doneErr =
                                std::make_shared<std::atomic<bool>>(false);
                            auto startFlush =
                                [](const char *name,
                                   const std::shared_ptr<std::atomic<bool>>
                                       &done) noexcept {
                                    try {
                                        std::thread([name, done] {
                                            {
                                                py::gil_scoped_acquire gil;
                                                try {
                                                    py::module_ sys =
                                                        py::module_::import(
                                                            "sys");
                                                    py::object stream =
                                                        sys.attr(name);
                                                    if (!stream.is_none())
                                                        stream.attr("flush")();
                                                } catch (...) {
                                                    // Best-effort per-stream
                                                    // flush
                                                }
                                            }
                                            done->store(
                                                true,
                                                std::memory_order_release);
                                        }).detach();
                                    } catch (...) {
                                        done->store(true,
                                                    std::memory_order_release);
                                    }
                                };
                            startFlush("stdout", doneOut);
                            startFlush("stderr", doneErr);

                            while (
                                (!doneOut->load(std::memory_order_acquire) ||
                                 !doneErr->load(std::memory_order_acquire)) &&
                                std::chrono::steady_clock::now() < flushUntil)
                                std::this_thread::sleep_for(
                                    std::chrono::milliseconds(1));

                            const auto left =
                                std::chrono::duration_cast<
                                    std::chrono::milliseconds>(
                                    totalUntil -
                                    std::chrono::steady_clock::now())
                                    .count();
                            if (left > 0)
                                engine::monitor::sink::settle(
                                    static_cast<uint32_t>(left));

                            allFlushed =
                                doneOut->load(std::memory_order_acquire) &&
                                doneErr->load(std::memory_order_acquire);
                            if (!allFlushed) std::_Exit(exitCode);
                        }
                        origExit(py::int_(exitCode));
                        return;
                    }
                    origExit(py::int_(exitCode));
                },
                py::arg("status"));
        } catch (const py::error_already_set &e) {
            LOG(Python, "Warning: could not wrap os._exit for output sink",
                e.what());
        }
    }

    // Release the GIL
    g_threadState = ::PyEval_SaveThread();

    // Setup the paths
    setPaths();

    // Say we are initialized
    g_initialized = true;

#if ROCKETRIDE_PLAT_WIN
    // Re-install the console control handler so that we get
    // console signals (e.g. Ctrl + C) instead of Python
    ::SetConsoleCtrlHandler(plat::consoleEventHandler, TRUE);
#endif

    LOG(Python, "Python initialization complete");
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Release the intepreter
///------------------------------------------------------------------------
Error deinit() noexcept {
    // Initialize the python
    LOG(Python, "Python deinit");

    // If we completed initialization
    if (g_initialized) {
        // Ensure the GIL is acquired for the Python interpreter
        ::PyEval_RestoreThread(g_threadState);

        // Release the config
        clearConfig();

        // Deinit
        auto status = ::Py_FinalizeEx();
        if (status < 0)
            LOG(Python, "Warning: Problem shutting down python", status);

        // No longer initialized
        g_initialized = false;
    }

    return {};
}

//---------------------------------------------------------------------
/// @details
///		We recognized this as a python execution, from above, and
///		now, we need to execute it
//---------------------------------------------------------------------
Error execPython() noexcept {
    Error ccode;

    // Acquire the GIL - even though we grab the GIL here, we don't
    // ever release it since Py_RunMain destroys the python instance
    // See below...
    ::PyEval_RestoreThread(g_threadState);

    // Execute python
    LOG(Python, "Python starting python main");
    auto exitCode = ::Py_RunMain();

    // If error, then log it
    if (exitCode) {
        ccode = APERR(Ec::Python, "Python error", exitCode);
        LOG(Python, "Python completed python main with error", ccode);
    }

    // This will be empty (no-eror) if executeArguments was not
    // called by dbgconn. If it was called, it represents any error that
    // we may have gotten
    if (g_processCommandLineResults) {
        ccode = g_processCommandLineResults;
        LOG(Python, "Python completed executeTasks with error", ccode);
    }

    // It's a pity, but Py_RunMain issues a finalize and there is no other
    // function to do similar command line parsing. So we need to say we
    // are longer initialized
    //
    //  See it for yourself at
    //      https://github.com/python/cpython/blob/main/Modules/main.c
    //      line 777
    g_initialized = false;

    // Clear the config info
    clearConfig();

    return ccode;
}

//---------------------------------------------------------------------
/// @details
///		Called by the C++ binding to execute the given arguments
//---------------------------------------------------------------------
Error executePythonArguments(py::object &argv) {
    Error ccode;

    // Do this while we have the GIL
    std::vector<Text> args;

    // Check if argv is a sequence (list or tuple)
    if (!py::isinstance<py::sequence>(argv)) {
        throw APERR(Ec::InvalidCommand,
                    "Invalid argument types in executeArguments");
    }

    // Convert the Python object to a sequence
    py::sequence seq(argv);  // This will work for both lists and tuples

    // Copy the arguments over from Python to C++
    for (size_t i = 0; i < len(seq); ++i) {
        std::string str = py::cast<std::string>(seq[i]);
        args.push_back(str);
    }

    // Debug: Log in Python (still within GIL)
    LOG(Python, "Python starting command line processing");

    // Unlock python - since we are being called by python, the GIL
    // is locked on entry to this function. So, in order to process
    // all of our pipes and complete our tasks, unlock it. It will
    // be locked again if we call back into python
    _block() {
        // Run this within a scope
        py::gil_scoped_release release;

        // Run the tasks specified on the command line
        ccode = engine::task::executeArguments(args);
    }

    // Save off any completion code
    engine::python::setProcessCommandLineResults(ccode);

    // Log the final output in Python (after re-acquiring the GIL)
    LOG(Python, "Python completed command line processing with", ccode);
    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///		The names are interned for the life of the process, and the views
///		handed out point into that pool. ap::Location holds string_views and
///		Error keeps a Location by value, so a location built over a
///		caller-local (or later overwritten) std::string outlives its own
///		storage - every later read of it, such as the completionError
///		property, then lands in freed memory. A pipeline's distinct
///		file/function names are bounded by its Python sources, so the pool
///		stays small; it is never pruned, which is what makes the views
///		permanently safe. unordered_set is node-based, so inserting never
///		moves an element another view already points at.
///
///		The pool and its lock are leaked on purpose rather than left as
///		ordinary function-local statics. Those are destroyed in reverse
///		order of construction, and engine::config::monitor()
///		(config/global.hpp) is constructed first - so the pool would be gone
///		while the monitor still holds Errors viewing into it, putting the
///		same dangling read back at shutdown. Leaking is what makes "life of
///		the process" exact; the memory is reclaimed by the OS when the
///		process ends.
//-------------------------------------------------------------------------
std::string_view internLocationText(std::string text) {
    static auto &internLock = *new std::mutex();
    static auto &internPool = *new std::unordered_set<std::string>();
    const std::lock_guard<std::mutex> guard(internLock);
    return *internPool.insert(std::move(text)).first;
}
}  // namespace engine::python
