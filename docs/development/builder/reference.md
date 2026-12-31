---
description: "How to run builds with ./builder: commands, modules, output layout, command-line flags and the C++ compiler toolchain."
---

# Build System Reference

How to **run** builds: commands, modules, output layout, CLI flags, and the C++
compiler toolchain. `./builder` is a declarative, modular build system for the
RocketRide monorepo.

To **write** build tasks — a package's `scripts/tasks.js`, control-flow helpers,
deduplication, state, patterns — see [Build System Authoring](authoring.md).

## Primary Command: `./builder build`

The recommended way to build the project is:

```bash
./builder build
```

This configures the environment, resolves dependencies, and builds all modules. Use `./builder build --sequential` if parallel builds cause resource issues.

---

## User Reference: Commands, Modules, and Output

### Per-module builds

```bash
# Windows
.\builder <module>:<command>

# macOS/Linux
./builder <module>:<command>
```

### Build commands

| Command | Description |
| ------- | ----------- |
| `<module>:build` | Full build with all dependencies |
| `<module>:compile` | Quick compile (skip setup if already done) |
| `<module>:clean` | Remove build artifacts |
| `<module>:test` | Run tests |

Not all modules support all commands. Run `./builder --help` for the full list.

### Modules reference

| Module | Description | Commands |
| ------ | ----------- | -------- |
| `ai` | AI/ML modules | build, clean, test, test-full |
| `aparavi-ui` | Aparavi AQL chat application | build, clean, dev |
| `builder` | Build system maintenance | inject, update |
| `check-externals` | 3rd-party interface contract test framework | run, test |
| `client-mcp` | MCP Protocol client | build, clean, test |
| `client-python` | Python SDK | build, clean, test, test-full |
| `client-typescript` | TypeScript/JavaScript SDK | build, check, clean, freeze, regen, test, test-full |
| `docs` | Documentation site | build, check, clean, dev, export, serve, test |
| `engine` | C++ engine and C++ nodes: compiled, or downloaded when the same C++ sources were built before | build, test, publish, signature |
| `events-ui` | Event monitor application | build, clean, dev |
| `explorer-ui` | File explorer application | build, clean |
| `hash` | C++ filter fingerprinting document content, for deduplication | build |
| `hello-ui` | RocketRide Hello — OSS landing application | build, clean, dev |
| `indexer` | C++ filter building the inverted word index for full-text search | build |
| `java` | JDK, JRE, and Maven (auto-installed for Tika) | setup-jdk, setup-jre, setup-maven |
| `mcp-widgets` | MCP Apps widgets (embedded UI served by the ai MCP module) | build, clean, test |
| `models` | LLM model sync | stamp-locals, update |
| `monitor-ui` | Server monitor web interface | build, clean |
| `nodes` | Pipeline nodes | build, clean, test, test-contracts, test-full |
| `parse` | C++ and Java filter extracting content from documents (Tika) | build |
| `playground-ui` | Playground: one front end for every agent (app + dev tool) | build, clean, dev, test |
| `profiler-ui` | cProfile process profiler | build, clean |
| `rocket-ui` | Data toolchain interface application | build, clean, dev, test, test-full |
| `server` | Server distribution, built around the engine: rocketlib, pip, the ai modules, the nodes, the shell and the clients | build, compile, clean, test, build-all, clean-all, configure-cmake, dev, package, run, setup-test-deps |
| `shared` | RocketRide shared source library | check-agent-files, check-gallery-tokens, gen-agent-files, gen-gallery-tokens, test |
| `shell` | Shell platform (host + frozen API surface) | build, check, clean, dev, freeze, regen, regen-derived, test |
| `sql-ui` | SQL Explorer application | build, clean, dev |
| `test-ui` | Test UI application | build, clean, dev |
| `ui` | All UI applications | build, clean, register |
| `vcpkg` | C++ package manager (auto-installed for server build) | bootstrap, clone |
| `vscode` | VSCode extension | build, compile, clean |
| `world-ui` | Hello World demo application | build, clean |

### Examples

```bash
./builder build
./builder server:build
./builder client-typescript:build client-python:build client-mcp:build
./builder playground-ui:build sql-ui:build
./builder vscode:build
./builder clean
./builder server:clean nodes:clean
./builder --help
```

### Building a C++ node

Each C++ node (`hash`, `indexer`, `parse`) is its own CMake project with its own
build action, for a change-build-test cycle on one node:

```bash
./builder hash:build
```

It takes the engine the same way `server:build` does — a download when the
engine cache holds one built from the same C++ sources, a source compile
otherwise (see [The engine: compiled or downloaded](#the-engine-compiled-or-downloaded)) —
and links the node against the engine in `dist/server`, never a build tree.

A node also links the native packages the engine was built with. It has no
vcpkg manifest of its own, so it installs from the engine's
(`packages/server/vcpkg.json`) into the same `build/vcpkg_installed` the engine
uses, and vcpkg does that while the node configures. Nothing has to be
installed by hand — but on a tree whose engine was **downloaded**, the first
node build pays for the packages, which is long when the binary cache has
nothing to offer.

Changing anything under `packages/server` gives the engine a new build hash, and
since a node's library records the engine it was built against, every node
rebuilds with it. The reverse is not true: changing one node rebuilds that node
only.

#### A node module must match the engine that loads it

A C++ node's classes derive from the engine's and read their members by
offset, so a module built against one engine and loaded by another would read
the wrong bytes. Every module that `rocketride_add_node` builds exports the
class-layout stamp of the engine headers it was compiled with
(`rocketrideNodeAbi`), and the engine checks it before the module's
`initializeNode` runs. A separately built or third-party module must be
rebuilt against the engine it loads into, with `rocketride_add_node`: a
hand-rolled CMake project exports no stamp, and is refused like a stale one.

A refused module is logged at the `Always` level, and the lookup that wanted it
fails with the same text instead of a bare factory-not-found:

```text
The node module <dist>/nodes/my_node/libmy_node.so for 'my_node' was built against another engine's class layout (its stamp <module stamp>, this engine's <engine stamp>); it is refused. Rebuild it against this engine
The node module <dist>/nodes/my_node/libmy_node.so for 'my_node' exports no rocketrideNodeAbi: it was built before the engine checked node layouts, against an unknown one; it is refused. Rebuild it against this engine
```

### The engine: compiled or downloaded

`engine:*` is the C++ side alone: the engine, the C++ node libraries, and the
runtime the engine starts with (the Python runtime of the vcpkg tree, the JRE
and jars, the compiler's runtime libraries). `server:build` calls it first and
then builds the distribution around it — rocketlib (`packages/rocketlib`), pip,
the ai modules, the Python nodes, the shell and the clients — from the checkout,
whether the engine was compiled or downloaded.

```bash
./builder engine:signature   # the signature of this checkout's C++ sources
./builder engine:build       # the engine and the C++ nodes: downloaded, or compiled
./builder engine:test        # build, pack the bundle, run the engine's C++ and Java suites
```

`engine:build` decides by one **signature**, a hash over what the C++ build is
made from and nothing else:

- `packages/server/engine`, `engine-core`, `engine-lib`, `engine-mod` and
  `cmake`, their `test` trees included (a cached engine is taken as tested, so
  an edit to a test alone has to be another signature); `CMakeLists.txt` and
  `vcpkg.json`
- the vcpkg version, `packages/java`, and the Java release the root
  `package.json` pins (`java.jdkVersion`, one Eclipse Temurin release in full,
  such as `17.0.21.1+2`), which the JDK and the bundle's JRE are downloaded by,
  from that release on GitHub
- the folder of every node under the node sources that has a
  `CMakeLists.txt` (found by that file, not listed anywhere), but for its
  `README.md`: `nodes:docs-generate` rewrites the READMEs during a build on
  `main`, `stage` and `develop`, and no library is compiled from one

Python is no part of it, so a change to rocketlib, `packages/ai` or a Python
node keeps the signature. With the signature in hand:

1. `dist/server` already holds an engine of this signature: nothing to do.
2. The `engine-cache` release holds a bundle named for it
   (`rocketride-engine-<first 16 hex>-<platform>`): downloaded and unpacked.
3. Otherwise the engine and the C++ nodes are compiled.

`--force` compiles whatever is there, `--nodownload` skips step 2, and a
`--cmake-config` other than `Release` always compiles (the cache holds Release
engines only).

`engine:test` packs the bundle first, from the list of files the compile steps
registered, so nothing a build adds to `dist/server` afterwards is in it. It
then stages what the test binaries need around the engine (`engtest` and
`nodetest` build pipelines, which import rocketlib, the ai modules and the nodes:
the `server:build` steps), compiles the three in one build and runs the engine's
five suites: `aptest`, `engtest` and `nodetest` (C++), then the Java tests of the
engine's jars (`engine:run-javatest`) and of the parse node's jar
(`engine:run-parsetest`). `server:test` runs them through `engine:test` and runs
none of them itself. A bundle that passes is
moved to `dist/artifacts/engine`, where the one that passed before stays until
then. An engine that came from the cache is not tested again: only bundles that
passed are published. Neither is one that already passed here at this
signature.

A pass is recorded, and a bundle released, only by a run of `engine:test` in
which all five suites ran whole and passed, for the bundle that run packed. A run
with `--catch` runs the tests it names and records nothing; `engine:mark-tested`
asked for by itself is refused. `engine:publish` publishes only the bundle of
the engine in `dist/server`, and only when that engine passed.

In CI the build job uploads each bundle that passed, and the `engine-cache` job
of `ci.yml` publishes them. `engine:publish` does the same from a machine with
`gh` signed in and write access to the releases.

### Build output layout

| Directory | Contents |
| --------- | -------- |
| `build/` | Temporary build artifacts |
| `dist/` | Final distributable outputs |
| `dist/server/` | Engine executable and runtime |
| `dist/server/test-logs/` | Output of the test servers, one `<suite>-server.log` per suite, written with `--verbose` and always in CI, traced at `debugOut` unless `--trace` is given. Each run replaces the file of the previous one. When tests fail, CI prints these files into the job log (step "Show test server logs"). Not packaged. Keep `--trace=debugProtocol` out of CI: it logs raw messages, `auth` keys included |
| `dist/clients/` | Client library packages |
| `dist/vscode/` | VSCode extension (.vsix) |
| `dist/examples/` | Example applications |

---

## CLI Usage

```bash
# Run a single action
./builder my-package:build

# Run multiple actions
./builder server:build nodes:build ai:build

# Run all builds (global command)
./builder build

# Run with options
./builder my-package:test --force           # Force rebuild (ignore cache/state)
./builder my-package:test --verbose         # Detailed output
./builder my-package:test --pytest="-s -v"  # Pass pytest args
./builder build --sequential                # Run modules sequentially
./builder build --autoinstall               # Install missing tools automatically
./builder build --arch=arm                  # Target architecture (macOS cross-compile)

# Show help
./builder --help

# List all actions (including internal)
./builder --list-actions

# Show dependency diagram for an action
./builder my-package:test --list-deps
```

### C++ build type: `--cmake-config`

`--cmake-config=<type>` sets the CMake build type (`CMAKE_BUILD_TYPE`) of the
engine, its test programs (`aptest`, `engtest`, `nodetest`) and the C++ nodes.

| Value | What it builds |
| ----- | -------------- |
| `Release` | Default. Optimized, with symbols |
| `RelWithDebInfo` | For C++ debugging on Windows: unoptimized, full PDBs |
| `Sanitize` | **Linux only.** ASan and UBSan in one build; builder rejects it on other platforms |
| `SanitizeFull` | **Linux only.** `Sanitize` with ASan in the vcpkg libraries too |

- builder does not remember the type between calls. Every call that builds or
  tests C++ code repeats it — the build call **and** the test call. A call
  without it asks for `Release`: it stops at the engine check below, or
  rebuilds parts of the tree as `Release`.
- The engine's "already built" check compares the sources **and** the type.
  When `dist/server` holds an engine built from the same sources as another
  type, builder stops and names both ways out: pass that type with
  `--cmake-config` to use the engine, or rerun with `--force` to rebuild it as
  the requested type. After a source change the build call rebuilds the engine
  as the requested type by itself.
- Only a `Release` build looks up and downloads the published engines: they
  are all `Release`, so any other type compiles. CI passes `--nodownload` as
  well, so the job makes no network lookup even without this rule.
- `server:package` packs only a `Release` engine and stops on any other type,
  so a `Sanitize` or `SanitizeFull` engine is never packaged.

#### Sanitizer build (`Sanitize`)

A `Sanitize` engine is for tests only: never deploy it, and never run untrusted
pipelines on it.

A `Sanitize` build does not check `container-overflow` (a read of the unused
capacity of a `vector` or `deque`): the vcpkg libraries are built
without ASan, so the C++ code here turns off the libc++ container annotations
(`-D_LIBCPP_HAS_NO_ASAN`) to agree with them. `SanitizeFull` (below) checks it.

A `Sanitize` build needs these variables in **every** call, the build call too
(the build already runs the new engine, for example to set up pip). The report
directory must exist and its path must be absolute:

```bash
mkdir -p "$PWD/sanitizer-reports"
export ASAN_OPTIONS="halt_on_error=0:detect_leaks=0:log_path=$PWD/sanitizer-reports/report"
export UBSAN_OPTIONS="halt_on_error=0:print_stacktrace=1:report_error_type=1:log_path=$PWD/sanitizer-reports/report"
if [ -x "$HOME/toolchains/llvm-18/bin/llvm-symbolizer" ]; then
  export ASAN_SYMBOLIZER_PATH="$HOME/toolchains/llvm-18/bin/llvm-symbolizer"
else
  export ASAN_SYMBOLIZER_PATH=/usr/lib/llvm-18/bin/llvm-symbolizer
fi
export RR_SUBPROCESS_ENV="ASAN_* UBSAN_*"

./builder server:build --cmake-config=Sanitize --nodownload
./builder server:test --cmake-config=Sanitize --nodownload
./builder nodes:test --cmake-config=Sanitize --nodownload

node scripts/ci/sanitizer-report.mjs "$PWD/sanitizer-reports"
```

- `halt_on_error=0`: a program keeps running after a report, so one run shows
  every error.
- `log_path`: ASan and UBSan share one runtime, so both options name the same
  prefix, and each process that reports writes all its reports to
  `<log_path>.<pid>`.
- `ASAN_SYMBOLIZER_PATH`: the path to `llvm-symbolizer`, which adds file and
  line to the reports. The LLVM release that `scripts/compiler-unix.sh`
  downloads ships it; with a system clang the apt `llvm-18` package provides it
  (it puts no unversioned `llvm-symbolizer` on `PATH`).
- `RR_SUBPROCESS_ENV`: the engine runs each task in its own engine process and
  passes it only an allowlist of variables. A trailing `*` passes every variable
  with that prefix, so these processes keep the sanitizer options.
- The exit code stays `0` after a report under `halt_on_error=0`.
  `node scripts/ci/sanitizer-report.mjs <dir>` counts and groups the reports in
  the directory and exits `1` when there is any.

The C++ runtime follows the compiler. The apt `libc++abi` makes ASan report
`alloc-dealloc-mismatch (operator new vs free)` each time an exception such as
`std::range_error` is destroyed; the LLVM release does not. CI therefore builds
without `--system-compiler`. The Sanitizers job runs on a runner with no usable
system clang, so `scripts/compiler-unix.sh` downloads the release (checked against
a pinned sha256) into `~/toolchains/llvm-18`, and the job fails if that directory
is missing. On a machine whose system clang the build takes, expect these reports.

CI runs this build and these tests in a separate job, on pull requests that
change C++ files and carry the `ci:sanitize` label (add the label, then push),
and on manual runs. The job is not part of `CI OK` yet.

#### Full sanitizer build (`SanitizeFull`)

`SanitizeFull` is `Sanitize` with the vcpkg libraries built with ASan too, from
their own triplet `x64-linux-clang-rocketride-asan`
(`packages/server/cmake/triplets`). ASan then checks the code inside the
libraries, and the libc++ container annotations stay on, so `container-overflow`
is checked as well. A `SanitizeFull` engine is for tests only, like a `Sanitize`
one.

- The triplet includes the regular one and adds the ASan flags. The regular
  triplet does not change, so its packages keep their binary-cache keys.
- The programs vcpkg builds to run during the build (the host triplet) take the
  same triplet: python3 checks the modules it has built with the host's Python,
  and a Python without ASan cannot load them.
- The libraries get ASan only, not UBSan. CPython, OpenSSL and aws-c-common call
  functions through pointers of another type on purpose, so UBSan's `function`
  check reports them by the hundreds, and the python3 port hung in its install
  step with it.
- The first build compiles every vcpkg package (about 13 minutes on 32 cores);
  later builds take them from the binary cache.
- vcpkg keeps the packages of one build only: a switch to `SanitizeFull` or back
  removes those of the other triplet from `build/vcpkg_installed`, and the next
  switch takes them from the binary cache again.
- A C++ node is configured from an empty CMake cache, so after a switch from
  `Release` it finds the libraries of the new triplet, not the ones the old cache
  recorded.

It needs the variables of `Sanitize`, with two more ASan options:

```bash
export ASAN_OPTIONS="halt_on_error=0:detect_leaks=0:detect_odr_violation=1:detect_invalid_join=0:log_path=$PWD/sanitizer-reports/report"

./builder server:build --cmake-config=SanitizeFull --nodownload
./builder server:test --cmake-config=SanitizeFull --nodownload
./builder nodes:test --cmake-config=SanitizeFull --nodownload
```

- `detect_odr_violation=1`: OpenSSL and zlib are linked into the engine and
  into Python modules, so each of their globals exists twice. By default ASan
  reports every such pair, tens of thousands of reports; `1` reports only the
  pairs of different size.
- `detect_invalid_join=0`: `crashpad_handler` starts its threads through its own
  `pthread_create`, and ASan reports a false `Joining already joined thread`.

Neither build checks LibBacktrace (built outside vcpkg), assembly code
(libcrypto, libffi, boost_context), prebuilt programs and packages (`gn`, the
JVM, Python wheels) or libc++ itself, so a read of the unused capacity of a
`std::string` is not caught.

CI runs this build and these tests once a week, in the night from Saturday to
Sunday (`.github/workflows/sanitize-full.yml`), and on manual runs. To run it on
a pull request with no merge conflict, add the `ci:sanitize-full` label; for
another run after a push, remove the label and add it again. It blocks no merge.

---

## Compiler toolchain (C++ engine)

The engine builds with **clang 16–18 + libc++** (it doesn't compile with clang ≥ 19).
`engine:setup-tools` (run by `scripts/compiler-unix.sh`) provisions it on **Fedora,
Ubuntu, and macOS**:

- **macOS** — uses the system **Apple Clang** (Xcode Command Line Tools) as-is.
- **Linux**:
  1. if bare `clang` is 16–18 with a working libc++, and the `ld.lld` and `llvm-ar`
     it runs (`clang -print-prog-name=<tool>`) are from its own LLVM version
     or a newer one (Crashpad and the engine library link with `-fuse-ld=lld`, and
     those two tools read the LLVM bitcode of the embedded Python, which is built
     with ThinLTO) → used as-is; otherwise the script says which is missing or
     older and what to install;
  2. otherwise, by default, a **self-contained LLVM 18 toolchain** (the pinned 18.1.8
     `clang+llvm` release, checked against a sha256 in `scripts/compiler-unix.sh`;
     bundles its own libc++) is unpacked into
     **`~/toolchains/llvm-18`** — **user-local, no root, system compiler untouched**.
     The builder points the build at it via `PATH`/`CC`/`CXX`/`LD_LIBRARY_PATH`.
- **One compiler on Linux** — with a system clang the builder sets `CC=clang` and
  `CXX=clang++`, whatever the shell has, so the `clang` in `PATH` builds vcpkg,
  the engine and the C++ nodes. In every case it also sets `ASM` to that clang:
  CMake would take `cc`, which may be gcc, for the assembler files of a package.
- **`dump_syms`** (crash-symbol generator) is fetched into `~/toolchains/bin`
  (root-free, checked against a pinned sha256) and added to the build `PATH`.
- To move to another LLVM or `dump_syms` release, change the version and its
  sha256 digests together in `scripts/compiler-unix.sh`: an archive with no
  pinned digest is refused.

### `--autoinstall` vs `--autoinstall --system-compiler`

Both install the non-compiler build dependencies via `apt`/`dnf` (needs root). They
differ only in **where the C++ compiler goes**:

- **`--autoinstall`** (default) — keeps clang **local**: uses the system clang if it
  passes step 1 above, else the `~/toolchains/llvm-18` toolchain. **Never touches the system
  compiler.**
- **`--autoinstall --system-compiler`** — installs a compatible clang **system-wide**
  via the package manager and repoints the default `clang++`:
  - **apt** — the distro's default `clang` if it's 16–18 (e.g. Ubuntu 24.04), else
    clang-18 from the distro archive or **apt.llvm.org** (e.g. Ubuntu 22.04) +
    `update-alternatives`.
  - **dnf** — only if the default `clang` is 16–18; Fedora's clang-22 has no matching
    libc++, so it **falls back to the `~/toolchains` toolchain**.
  - Needs root. If root isn't available (or `sudo` can't authenticate non-interactively)
    it errors and asks you to run with `sudo` or drop `--system-compiler` — it does
    **not** silently fall back to the tarball.

### Install policy & ownership

Root-free `~/toolchains` downloads (the LLVM toolchain, `dump_syms`) install
**automatically**, with or without `--autoinstall`. Distro **packages** install only
under `--autoinstall`. Anything placed in a user home (`~/toolchains`) is installed
**as the invoking user** — never as root — even when the script runs under `sudo`.

### Compatibility (glibc) — why CI builds on the oldest LTS

A binary's **glibc floor is set by the build host, not the compiler**. Building on
Ubuntu 22.04 (glibc 2.35) with either the tarball or apt.llvm.org clang-18 produces a
binary that runs on 22.04 **and newer**; building on 24.04 (glibc 2.39) would **not**
run on 22.04. So release/CI builds run on the **oldest supported LTS** (currently
`ubuntu-22.04`), and `--system-compiler` there installs clang-18 via apt.llvm.org
(faster than the tarball, same glibc floor). The clang version never changes the floor.

### Building manually with clang

To compile outside the builder (e.g. a raw `cmake`/`ninja` invocation), source the
env helper to point `CC`/`CXX`/`ASM`/`PATH`/`LD_LIBRARY_PATH` at the same toolchain:

```bash
. scripts/setenvs.sh
```

It uses `~/toolchains/llvm-18` if present, otherwise the system clang, and always
adds `~/toolchains/bin` (for `dump_syms`) to `PATH`.

