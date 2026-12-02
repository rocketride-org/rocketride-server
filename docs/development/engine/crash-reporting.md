---
description: "How the engine writes a minidump when it crashes, and how to symbolicate one with the same workflow on every platform."
---

# Crash reporting

When the engine crashes it can write a **minidump** -- a compact snapshot of the
process state at the moment of the fault. Minidumps use the same format on every
platform, so one symbolication workflow covers all of them.

Dumps are **opt-in**: a minidump holds process memory, so the engine writes one
only when started with `--dumps`. Without it a crash is still logged, but the
engine starts no `crashpad_handler` and writes no dump.
Like the `--log.*` switches it takes a boolean value: `--dumps=false` (or `0`,
`no`) keeps dumps off, and so does a value that is not a boolean. `eaas.py` passes its own `--dumps` on to
the task processes it starts, as given; a pipeline's own task arguments cannot
turn it on.

- **Linux & macOS:** [Crashpad](https://chromium.googlesource.com/crashpad/crashpad/)
  runs its handler (`crashpad_handler`) out-of-process. It ships next to the
  engine binary and is started at engine startup.
- **Linux, a fatality that raised no signal** (an assertion, `_fatality`): with
  `--dumps` the engine has Crashpad write the dump and reports it before it
  writes its crash line, as for a signal and as on Windows.
- **Windows:** the engine writes the dump in-process via the native DbgHelp
  `MiniDumpWriteDump` API. The handler is installed inside `engine.dll`, the
  shared module `engine.exe` loads and hands off to immediately -- so a crash
  during a run symbolizes against `engine.dll.pdb`, not `engine.exe.pdb`.

## Where dumps go

Crashpad first writes the dump into a private Crashpad database under the system
temp dir, named `rocketride-crashdb-<uid>-<exe-hash>`. Engines running at the
same time share it, so each dump is matched to its process by the process ID and
process start time it records. The start time keeps a recycled process ID from
being mistaken for the process that crashed.

In both cases below, the crashing process then moves the dump into the configured
crash-dump location and notifies the monitor before it exits, so the caller
learns of the crash at crash time, as on Windows.

- **Linux:** Crashpad catches the fatal signal and writes the dump before the
  process continues.
- **macOS:** Crashpad normally dumps on `EXC_CRASH`, which the kernel raises only
  once the process is already dying. So the engine catches the fatal signal
  itself, asks Crashpad to write the dump right away, and then stops Crashpad
  from writing a second one on `EXC_CRASH`. The dump records Crashpad's
  simulated exception rather than `EXC_BAD_ACCESS`, but the crashing thread's
  real registers, so it symbolizes to the faulting frame. Crashes that raise no
  signal (for example `EXC_GUARD`, or the process being killed for exceeding a
  resource limit) are still dumped on `EXC_CRASH`, and that dump stays in the
  database.

A process forked from the engine without `exec` (for example a Python
multiprocessing worker) is still dumped by Crashpad, but only the engine process
itself reports at crash time. The forked process's dump stays in the database.

A dump that no process reported at crash time (those above, or a process killed
while reporting) stays in the database: no task run takes it, because nothing
ties it to that task. Get it by hand, as below.

The database directory is created `0700` and re-checked on every start. If it
already exists but is a symlink, is owned by another user, or grants group or
other access, the engine logs an error and turns crash reporting off rather than
write minidumps -- which contain process memory -- somewhere another user can
read them.

The uid and the executable hash keep separate users and separate installs apart.
Two instances of the *same* install running as the *same* user still share one
database, which then holds the unreported dumps of both. Give each instance its
own `RR_CRASHDB_DIR` to keep them apart.

| Variable | Purpose |
| --- | --- |
| `RR_CRASHPAD_HANDLER` | Override the handler path (relocated installs, containers). |
| `RR_CRASHDB_DIR` | Override the crash database directory. The same ownership and mode checks apply, so let the engine create it -- a directory you pre-create with the usual `0755` umask is rejected. `chmod 700` it if it must exist first. |

They were `ROCKETRIDE_CRASHPAD_HANDLER` and `ROCKETRIDE_CRASHDB_DIR`. The engine reads only the new names, and a
server whose environment still sets an old one refuses to start and names its replacement. Each task's engine
gets both settings from the server by name.

## Kernel core dumps (Linux)

On Linux the engine clears its dumpable flag (`prctl(PR_SET_DUMPABLE, 0)`) as
it starts, with or without `--dumps`. So the kernel makes no core dump of it:
not to a `core` file, and not through a piped `core_pattern` (systemd-coredump,
apport, WSL's `wsl-capture-crash`). A piped pattern takes a dump whatever
`RLIMIT_CORE` says, so `ulimit -c 0` does not stop it. A core holds the
engine's whole memory. A crash, and an engine fatality once a fatality
handler is up (below), end in `abort()`, and before this the kernel held the
dying process until all of its memory had streamed to the host's handler.
That took seconds, longer than the server waits from
an engine's crash line to its exit, so the server refused the crash line and
reported `SIGABRT` instead. With `--dumps`, Crashpad still writes its minidump:
it sets the flag for the dump and clears it again.

The flag has other effects. While it is clear, the process's sensitive
`/proc/<pid>` entries (`environ`, `fd`, `io`, `maps`, `mem`) are root-only, and
a same-user debugger or profiler (`gdb -p`, `py-spy`) cannot attach. A debugger
that starts the engine itself (`gdb --args engine ...`) still works.

| Variable | Purpose |
| --- | --- |
| `RR_DUMPABLE` | `1` keeps the engine dumpable, for a developer who wants to attach to a running engine or get kernel cores. Read at native start, by the engine and by each task (it is passed to tasks). Ignored by an engine started `--saas` or `--hosted`, which always clears the flag. Off by default. |

`RR_PROC_PRIVATE=1` (or a hosted engine) still clears the flag again from
Python, so it wins over `RR_DUMPABLE`.

## What the server learns

A crashing engine sends its monitor at most two lines before it exits:

- `>DUMP*<file>` -- the dump's file name, only with `--dumps` and only when a
  dump was written.
- `>EXIT*Crash*<text>*<place>` -- the crash: the exception code (Windows,
  `Application caught unhandled SEH exception: 0xc0000005`), the signal
  (`Application received system signal: SIGSEGV: Invalid access to storage (11)`)
  or the JVM's abort and exit hooks (`JVM called abort on thread <N>`). It never
  names the dump.

On Linux and macOS a JVM hook's dump, like the dump of any other fatal error, is
written by `abort()` after `>EXIT`, so its `>DUMP` may arrive after the task
has ended, or not at all.

`eaas.py` shows `Crash dump: <file>` and `Unexpected termination: <text>` in the
task's console, ends the task as `Stopped unexpectedly` (status and exit
message) and records the run's outcome as `error`. A task process that sent no
`>EXIT`, with no stop requested and not killed by the server, ends the same way
when a crash signal (`SIGSEGV`, `SIGBUS`, `SIGFPE`, `SIGILL`, `SIGABRT`) or an
OOM kill (`SIGKILL`) ended it, or on Windows a crash exception code such as a
fast fail's `0xc0000602`: these skip the engine's handlers. Its console then
shows `Unexpected termination: <name> (code <N>)`, for example
`Unexpected termination: SIGKILL (code 9)`. Any other exit code, such as
`exit(-1)` or Ctrl+C, reads `Stopped`. A start that fails with a fatal error
before any fatality handler is up, such as a log file that cannot be opened,
exits with code 1 on every platform, writes no dump and reads `Stopped`; a
crash then still ends as a crash. The monitor registers a fatality handler as
it starts. On Linux with `--dumps`, Crashpad registers one earlier, as it
starts in `plat::init()`: a fatal error after Crashpad starts and before the
monitor is up, such as a failed allocation, is still dumped and ends in
`abort()`.

A task in a container or a pod (`--runtime=docker`, `--runtime=k8s`) is a Linux
process whatever the engine's platform, so it reads as on Linux above. Its
runtime reports the signal that ended it as an exit code of 128 plus the
signal's number, which the engine reads by Linux's numbers; an out-of-memory
kill adds what the runtime saw. [Tasks in
Containers](../../public/product/operate/self-hosting/task-containers.md#when-a-task-ends-without-reporting-it)
has the details. A crash the engine reports itself reads the same in every
runtime. With `--dumps` the task writes its dump inside the container, which is
removed when the task ends. A start that fails with a fatal error before any
fatality handler is up reads `Stopped` in a pod, but `Failed to start` in a
container: the engine ends before the server reads the container's address.

A CLI process carries such a task's input and output. When that connection
ends first, the task's input closes and `--autoterm` ends the task with exit
code 0 and no `>EXIT`. The engine reads that pair as a task that was cut off:
`Stopped unexpectedly`, with `Unexpected termination: <what happened>` in the
console, and exit code 1 on record. A node whose own code ends the process with
exit code 0 looks the same from outside and reads the same.

A pod task can be lost in two more ways, and both read `Stopped unexpectedly`
on every platform. Its output has ended and its pod shows no exit code: the
engine deletes the pod. Or its pod is gone before it showed an exit code, and
the engine had not deleted it. A pod that someone else deletes while its task
runs gets `SIGTERM` first: the task reports its cancel and reads `Stopped`, as
a cancel from outside does for a child process. A forced delete
(`--grace-period=0 --force`) can remove the pod before that report arrives;
the task then reads `Stopped unexpectedly`, as above.

A stop by the server reads `Stopped` with exit code 0 and an empty exit message
on every platform, also after a restart, whatever the engine reports while it
stops.

## Getting a dump by hand

A dump left in the database is already a complete minidump: take it from there.

```bash
# after the crash -- the glob avoids computing the exe hash yourself
# (with RR_CRASHDB_DIR set, look in "$RR_CRASHDB_DIR"/pending/)
ls -l "${TMPDIR:-/tmp}"/rocketride-crashdb-$(id -u)-*/pending/*.dmp
```

Read `pending/`, not `new/`: Crashpad writes into `new/` and moves the report to
`pending/` once it is complete.

A dump the crashing process reported is no longer in the database. It has been
moved to the crash-dump location -- `<base>/logs/` when a task set it, otherwise
the system temp dir -- and renamed to
`<exe>.<version>.<build>.<host>.<UTC-timestamp>.<pid>.dmp`.

## Generating symbols

A minidump on its own is not human-readable -- you need Breakpad-format `.sym`
files that match the exact crashed build. `Release` builds and Linux `Sanitize`
builds (`--cmake-config=Sanitize`) generate them automatically with modern
[Mozilla `dump_syms`](https://github.com/mozilla/dump_syms) (DWARF-5 capable) into
a `symbols/` store next to the engine, keyed by debug-ID:

```text
symbols/<module>/<debug-id>/<module>.sym
```

The build setup (`engine:setup-tools`) fetches a prebuilt `dump_syms` and puts it on
the build `PATH` automatically, so symbols are generated out of the box. If it's
still missing the build prints `WARNING: dump_syms not found` and the step is
skipped (you can also install it manually with `cargo install dump_syms`, or
override with `-DROCKETRIDE_DUMP_SYMS=/path`). The `symbols/` store is retained in
the release artifact. See the compiler-toolchain section in the builder docs.

## Investigating a dump

`lldb`, `minidump-stackwalk`, and `minidump-2-core` are expected on your `PATH` (see
Installing below). Use the exact binary that crashed (`dist/server/engine`,
`build/core/tests/core_tests`, ...); its symbols come from the shipped `symbols/`
store or the separated `.debug` next to it (via `.gnu_debuglink`).

### Installing the readers (one time)

`dump_syms` (symbol generation) is installed by `engine:setup-tools`; the dump
readers are not. Build/fetch them and put them on your `PATH` (`/usr/local/bin`
below; anywhere on `PATH` works). `lldb` and `gdb` come from your distro or LLVM.

```bash
# minidump-stackwalk -- prebuilt from rust-minidump. Pin a release and verify
# its checksum before installing; bump `version` when you need a newer build.
version=v0.26.1
asset=minidump-stackwalk-x86_64-unknown-linux-gnu.tar.xz
base_url="https://github.com/rust-minidump/rust-minidump/releases/download/${version}"
curl -fsSL -o "/tmp/${asset}" "${base_url}/${asset}"
curl -fsSL -o "/tmp/${asset}.sha256" "${base_url}/${asset}.sha256"
(cd /tmp && sha256sum -c "${asset}.sha256")
tar -xJ -C /tmp -f "/tmp/${asset}"
sudo install -m755 /tmp/minidump-stackwalk-*/minidump-stackwalk /usr/local/bin/

# minidump-2-core -- built from breakpad (needs g++)
git clone --depth 1 https://chromium.googlesource.com/breakpad/breakpad /tmp/breakpad
git clone --depth 1 https://chromium.googlesource.com/linux-syscall-support /tmp/breakpad/src/third_party/lss
g++ -std=c++17 -I/tmp/breakpad/src -o /tmp/minidump-2-core \
  /tmp/breakpad/src/tools/linux/md2core/minidump-2-core.cc \
  /tmp/breakpad/src/common/path_helper.cc \
  /tmp/breakpad/src/common/linux/memory_mapped_file.cc \
  /tmp/breakpad/src/common/linux/safe_readlink.cc
sudo install -m755 /tmp/minidump-2-core /usr/local/bin/

# gdb:  Fedora -> sudo dnf install -y gdb   |   Debian/Ubuntu -> sudo apt install -y gdb
```

### minidump-stackwalk + the `.sym` store (field workflow, no binary needed)

```bash
minidump-stackwalk --human --symbols-path dist/server/symbols crash.dmp
```

Frames showing `module + offset` with no names mean the build lacks a GNU build-id
or the symbols don't match it (debug-ID mismatch).

### LLDB -- reads the minidump directly (recommended when you have the binary)

```bash
DEBUGINFOD_URLS= lldb --batch \
  -o "settings set symbols.enable-external-lookup false" \
  -o "target create <binary> --core crash.dmp" \
  -o "bt" -o quit
```

LLDB relocates the PIE automatically from the minidump's module base -- clean
symbolized backtrace, no core conversion.

Clear `DEBUGINFOD_URLS` and disable external lookup, or LLDB appears to hang.
Ubuntu ships with `DEBUGINFOD_URLS=https://debuginfod.ubuntu.com`, so LLDB blocks
on a network symbol fetch for every module in the dump. Both switches only drop
symbols for system libraries you already don't have locally -- the target
binary's own DWARF is inline, so its frames still symbolize. On a large,
statically-linked binary the first `target create` may still take a few seconds
to index that DWARF; that is work, not a hang.

### Worked example (`core_tests`)

The `crashpad` test in `core_tests` crashes a child started with `--dumps`, which
moves its own dump into the crash-dump location, named by the pattern above.
Point LLDB at the test binary and that dump:

```bash
DEBUGINFOD_URLS= lldb --batch \
  -o "settings set symbols.enable-external-lookup false" \
  -o "target create dist/server/core_tests --core /tmp/core_tests.3.3.0.9999.tiger.20260729T163801Z.1642339.dmp" \
  -o bt -o quit
```

```text
Core file '/tmp/core_tests.3.3.0.9999.tiger.20260729T163801Z.1642339.dmp' (x86_64) was loaded.
* thread #1, stop reason = signal SIGSEGV
  * frame #0: 0x00006116339340be core_tests`ap::application::TestMain() at test_main.ipp:106:16
    frame #1: 0x000061163393364a core_tests`main [inlined] ap::application::Main() at main.cpp:31:27
    ...
    frame #9: 0x00006116334b7715 core_tests`_start + 37
```

Frame #0 lands on the deliberate null-deref the crash-child test performs, which
confirms the full loop end to end: `crashpad_handler` wrote the dump, the crashing
process moved it into place, and LLDB symbolized it back to the exact source line.

### GDB -- via a converted core

Crashpad minidumps carry no auxiliary vector, so a converted core has no PIE load
bias for GDB to auto-apply -- pass the module base explicitly (read it from the dump):

```bash
minidump-2-core crash.dmp > crash.core
base=$(minidump-stackwalk --json crash.dmp | python3 -c \
  'import json,sys;b="<binary-basename>";print(next(m["base_addr"] for m in json.load(sys.stdin)["modules"] if b in (m["filename"] or "")))')
gdb --core crash.core -ex "add-symbol-file <binary> -o $base" -ex "bt 7"
```

Do **not** pass the binary as GDB's first argument (that loads it at 0);
`add-symbol-file ... -o <base>` places the symbols at the real address. Frames past
`main` are stack-scan noise (no libc CFI) -- `bt 7` shows the meaningful ones, or
`dnf debuginfo-install glibc` for a clean libc unwind.

Wrap it in a shell function (convert -> read base -> launch GDB):

```bash
gdbdump() {  # gdbdump <binary> <dump.dmp>
  local bin="$1" dmp="$2"
  local core; core=$(mktemp /tmp/gdbdump.XXXXXX.core)
  trap 'rm -f "$core"' RETURN
  minidump-2-core "$dmp" > "$core" || return 1
  local base; base=$(minidump-stackwalk --json "$dmp" 2>/dev/null | BIN_PATH="$bin" python3 -c \
    "import json,sys,os;b=os.path.basename(os.environ['BIN_PATH']);print(next(m['base_addr'] for m in json.load(sys.stdin)['modules'] if b in (m['filename'] or '')))")
  gdb --core "$core" -ex "add-symbol-file $bin -o $base" -ex "bt 7"
}
# gdbdump dist/server/engine /tmp/<dump>.dmp
```

**Windows** -- open the `.dmp` directly in **WinDbg** or Visual Studio with
`engine.dll.pdb` and `engine.exe.pdb` available (both ship in the release
archive, beside `engine.exe`).

## Memory capture

Crashpad captures a targeted snapshot (thread stacks and register/exception
memory), not the full heap, and has no full-memory flag. To capture more,
nominate specific ranges at runtime via `CrashpadInfo::set_extra_memory_ranges()`
-- mirroring the Windows path, which widens the dump when the `Heap` log channel
is enabled or in debug builds.
