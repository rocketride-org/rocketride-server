# check-externals: 3rd-party interface contract tests

Catches breaking API changes in upstream Python packages **before** they ship to customers.

## Why this exists

In May 2026, `img2table 2.0` moved `OCRInstance` from `img2table.ocr.base` to `img2table.ocr._types`. Our OCR node started failing in production with `No module named 'img2table.ocr.base'`. The fix landed in [commit c4aa67921](https://github.com/aparavi/rocketride-server/commit/c4aa67921), but only **after** the breakage shipped, we found out from a customer.

This tool catches the next one in CI instead.

## What it does

For every `.py` file in `nodes/`, `packages/ai/`, `packages/client-python/`, and `packages/rocketlib/`, the framework:

1. Walks the AST to find every third-party `import` and every attribute chain you use on the imported objects.
2. Builds a per-component contract automatically, no manual work needed for ~90% of code.
3. At test time, tries to import each symbol and walk each chain against the **installed** package versions. If anything is missing, the test fails and names the broken `(tree, component, package)`.

It never calls real APIs. It only loads modules and reads attributes.

## Run it locally

```sh
# Full suite (builds engine + all 4 trees first)
./builder.cmd check-externals:run

# Force a fresh constraint resolution (deletes the engine's constraints cache)
./builder.cmd check-externals:run --rebuild-cache

# Filter to one package / one node (substring match on `<tree>/<component>/<package>`)
./builder.cmd check-externals:run --pattern=twelvelabs

# Unit tests for the framework itself (fast — only builds the engine)
./builder.cmd check-externals:test
```

## Options reference

There are two ways to invoke the framework: via `builder` (recommended; handles build deps + engine resolution) or directly under the engine binary (faster iteration; assumes everything is already built). The flag set differs slightly between the two layers.

### Builder flags (`./builder.cmd check-externals:run|test`)

| Flag | Applies to | What it does |
| ---- | ---------- | ------------ |
| `--rebuild-cache` | `:run` | Deletes `<engine>/cache/constraints.txt`, `<engine>/cache/requirements.hash` AND `<engine>/cache/satisfied/`, forcing `ensure_constraints()` to recompile via `uv pip compile` from scratch and every requirements file to be resolved again. Used by the nightly cron lane to catch fresh upstream releases. |
| `--pattern=SUBSTR` | `:run`, `:test` | Generic substring filter passed to the underlying invocation. For `:run` it filters triple ids (`<tree>/<component>/<package>`). For `:test` it maps to pytest's `-k` expression. **Repeatable**, multiple `--pattern=` values combine with OR semantics for `:run` (forwarded as separate `--pattern` flags to the CLI), and are joined with ` or ` into a single `-k` expression for `:test` (pytest only accepts one `-k`). |
| `--pytest-pattern=EXPR` | `:run`, `:test` | Back-compat alias. Single-value (overwrites on repeat). Same behavior as `--pattern` for `:run`; reaches pytest's `-k` for `:test`. Prefer `--pattern` going forward, especially when you want repeat semantics. |

Plus the standard global builder flags (`--verbose`, `--force`, `--log=FILE`, etc.), see `./builder.cmd --help` for the full list.

### Direct CLI flags (`engine tools/contract_checks/cli.py`)

Use these when the engine + trees are already built and you want a faster inner loop without the builder pipeline. Same `check-externals:run-checks` action runs internally, just without the build-step preamble. Besides every `requirement*.txt` under a tree's root, the run installs the files a tree names in `Tree.requirements` (`trees.py`): client-python names `tools/contract_checks/requirements-client-python.txt`, the dependencies and the `[otel]` extra its `pyproject.toml` declares, because no file under its root names them (`_app_pack` imports `pathspec`, `otelbridge` the OTLP/HTTP exporter). A self-test keeps the file equal to `pyproject.toml`.

**Flags marked "repeatable" below can be specified multiple times**, repeated values combine with **OR semantics within the flag** (any match accepts the row), **AND across flags** (e.g., `--tree=nodes --tree=ai --package=requests` = "rows where tree ∈ {nodes, ai} AND package == requests").

| Flag | Repeatable? | What it does |
| ---- | ----------- | ------------ |
| `--tree=NAME` | yes | Limit the run to one or more configured trees. Valid names: `nodes`, `ai`, `client-python`, `rocketlib` (see [trees.py](src/contract_checks/trees.py) for the full list). Omit to run all four. Multiple: `--tree=nodes --tree=ai`. |
| `--package=NAME` | yes | Limit checks to one or more third-party packages by **exact top-level name** (e.g., `requests`, `img2table`, `twelvelabs`). Walks every tree+component but only reports rows for those packages. Multiple: `--package=requests --package=img2table`. |
| `--pattern=SUBSTR`, `-k SUBSTR` | yes | **Substring** filter on the full triple id `<tree>/<component>/<package>`. Looser than `--package`: `--pattern=db_` matches `db_mysql`, `db_neo4j`, etc. Multiple-pattern OR: `--pattern=img --pattern=twelve` matches either substring. |
| `--requirements=FILE` | yes | Limit checks to packages listed in the given `requirements.txt`. Reads the file, normalises distribution names per PEP 503 (`PyYAML` → `pyyaml`), then maps them to Python module names via `importlib.metadata.packages_distributions()` (so `Pillow` correctly resolves to `PIL`). Useful for "*I just bumped this requirements file, verify everything it affects.*" Multiple files: the resolved package sets are unioned. |
| `--no-install` | no | Skip the per-component `depends()` calls entirely. Only verifies what's already installed in the engine's site-packages. Big speedup for iteration when you know the env is already correct; misses packages that need installing. |
| `--fail-on-missing` | no | Treat a package that is not installed ("package not installed in engine env", or "its requirements file could not be installed") as a hard failure instead of a `[SKIP]`. Default behavior is skip, the lane's job is to flag interface drift, not absence. Useful when you want to confirm everything that *should* be installed actually is. |
| `--install-all` | no | Ignore `# contract-check: skip-install` markers in requirements files and attempt to install every `requirement*.txt` under the scanned trees and every file a tree names. PR lanes respect the markers (fast); nightly cron lanes use this flag for full coverage. See [`# contract-check: skip-install`](#-contract-check-skip-install) below. |
| `--own-folder=FILE` | no | Check only the components `FILE` belongs to, after installing `FILE` as a process with no folder of its own does: into a folder of its own when `FILE` does not resolve under the engine's versions, and against that resolve's pins. A full run starts one such process for each such file (see [`[own-folder]`](#own-folder-stdout) below); run it by hand to look at one such node. The other filters apply too. `--no-install`, a missing `FILE`, and a `FILE` the run would not install (not a file the run installs: a `requirement*.txt` under a tree `--tree` selects, the file such a link points to, or a file such a tree names; or marked `disable`, or `skip-install` without `--install-all`) are argument errors. A run hands on the modules its `--requirements` selected, so that process does not map those files again. |
| `--verbose`, `-v` | no | Print `OK` and `SKIP` rows in addition to `FAIL`. **Default is FAIL-only**: the framework stays quiet when everything is green so red rows pop out, and the summary line (`N passed, M skipped, K failed`) always prints regardless. Turn on for debugging or when you want to confirm exactly which entries the framework saw and skipped. |

### Examples

```sh
# Verify everything across all four trees (slow first time; cached after)
./builder.cmd check-externals:run

# Just the twelvelabs node, full builder pipeline
./builder.cmd check-externals:run --pattern=twelvelabs

# Iterate on the framework — direct invocation, only verify packages already installed
engine tools/contract_checks/cli.py --tree=nodes --package=img2table --no-install

# Verify everything affected by a requirements.txt change (useful before pushing a dep bump)
engine tools/contract_checks/cli.py --requirements=nodes/src/nodes/db_mysql/requirements.txt

# Two trees at once
engine tools/contract_checks/cli.py --tree=nodes --tree=ai

# Two packages, OR semantics — see rows for either
engine tools/contract_checks/cli.py --package=img2table --package=twelvelabs

# Two substring patterns, OR semantics — matches "img2table" AND "twelvelabs" rows
engine tools/contract_checks/cli.py --pattern=img --pattern=twelve

# Two requirements files: union of packages from both
engine tools/contract_checks/cli.py --requirements=nodes/src/nodes/db_mysql/requirements.txt --requirements=nodes/src/nodes/db_neo4j/requirements.txt

# Verbose: also print OK and SKIP rows (default is FAIL-only)
engine tools/contract_checks/cli.py --tree=nodes --package=img2table --verbose

# Confirm the engine env has everything (no skips allowed)
engine tools/contract_checks/cli.py --fail-on-missing

# Nightly cron pattern: fresh constraint resolution + full run + install everything
./builder.cmd check-externals:run --rebuild-cache --install-all
```

## What gets checked **automatically** (no work for you)

If you write normal Python in a normal node, the framework already covers:

- Plain `import X` and `from X import Y`, verified to still resolve.
- `from X import Y` inside a function body, not just at the top of the file.
- `try / except ImportError` shims that swap import paths for version compatibility (rerouted to an `any_of` group automatically).
- SDK client patterns like `client = SomeSDK(...); client.foo.bar(...)`, the AST follows the variable assignment, generates a safe construction with dummy args (strings become `"x"`, ints become `0`), and walks the attribute chain.

For most new nodes you don't have to add anything. Just write code; the framework finds the contracts.

## When you **do** need a manifest

A manifest is a small Python file at `<your-node>/external_contracts.py`. Add one when:

1. **An upstream symbol is version-gated**: e.g., a module that was renamed or removed across major versions. Use `applies_when='<2.0'` (see [Version-gated entry](#version-gated-entry-applies_when) below) so the framework skips the check on installed versions that don't apply, instead of failing.
2. **You want a heavy-class chain to be a hard requirement, not best-effort.** Auto-extracted heavy classes are best-effort: if construction with dummy args can't succeed, the check is silently demoted to SKIP (see [Auto-extracted vs manifest: the trust gradient](#auto-extracted-vs-manifest-the-trust-gradient) below). Declaring the heavy class in a manifest with a safer `construct` expression turns the chain check into a hard FAIL on breakage, a real CI assertion instead of a best-effort one.
3. **You want to lock in coverage even after refactors**: manifests survive code reorganizations that move the constructor call between functions.
4. **You need to express a multi-version contract** more explicitly than `try/except` (e.g., when version-detection isn't via `ImportError`).

For false positives **and** for legitimately-optional imports, prefer the inline comment over a manifest:

```python
import some_optional_dep  # contract-check: ignore  reason: loaded only when feature X is on
```

The marker is the right tool for two related shapes:

- **False positive**: the framework auto-detected a third-party import that's actually loaded through some indirect mechanism (importlib, plugin loader, configuration-driven dispatch) and shouldn't be statically verified.
- **Defensive optional**: the consuming code wraps an import in a permissive try/except with a default fallback. The framework's auto-detection only treats *narrow* `except (ImportError, ModuleNotFoundError):` as an import guard; broader catches like `except Exception:` (intentional in some defensive shims to also catch attribute-access errors during a downstream patching dance) leave the inner import flagged as required. Mark those imports with `# contract-check: ignore` so the framework matches the author's intent.

Real examples from this repo:

```python
# nodes/src/nodes/llm_anthropic/anthropic.py — optional monkey-patch
try:
    import langchain_core.utils.tokenization as _tok  # contract-check: ignore  optional monkey-patch path; outer except handles absence

    ...
except Exception:
    pass

# nodes/src/nodes/llm_mistral/IGlobal.py — falls back to built-in Exception
try:
    from mistralai.exceptions import (
        MistralException,
    )  # contract-check: ignore  optional, falls back to built-in Exception
except Exception:
    MistralException = Exception

# nodes/src/nodes/pinecone/IGlobal.py — moved between pinecone versions
try:
    from pinecone.core.client.exceptions import (
        ApiException as _ApiException,
    )  # contract-check: ignore  optional, path moved between pinecone versions; outer handler covers absence

    ...
except Exception:
    pass
```

Always include a short *why* after the marker, it saves the next maintainer a `git blame` trip.

## `# contract-check: skip-install`

Two sibling markers for **requirements files** (a parallel to `# contract-check: ignore` for Python imports). The framework's install hook recursively walks every `requirement*.txt` under each scanned tree (matching the engine's own `requirement*.txt` glob) and feeds each to `depends()`. Two markers opt files out, with different strengths:

| Marker | Default lane behaviour | Under `--install-all` | Use for |
| ------ | ---------------------- | --------------------- | ------- |
| `# contract-check: skip-install` | Skip: `[skip-install]` line | **Installs**: `[install-all]` bypass line | Heavy Tier-2 bundles (kokoro, whisper, etc.). PR lane fast; nightly verifies. |
| `# contract-check: disable` | Skip: `[disable]` line | **Still skipped**: `[disable]` line, no bypass | Fundamental incompatibilities (surya/trocr's opencv pin) where attempting install just produces a guaranteed `[install-failed]`. Paired with `# contract-check: ignore` on the consuming imports so the contract isn't checked either. |

`disable` is strictly stronger than `skip-install`. If a file has both, `disable` wins.

Mark a file by placing the marker on its own comment line (typically at the top so it's the first thing a reader sees):

```text
# contract-check: disable  reason: surya transitively pins opencv-python-headless==4.11.0.86; the ai.common.opencv runtime shim handles the override; uv can't replay it.
surya-ocr>=0.17.0
…
```

### Output routing

Install-layer status lines (`[disable]`, `[skip-install]`, `[install-all]`, `[install]`, `[own-folder]`) go to **stdout** alongside the contract check output (`[OK]`/`[SKIP]`/`[FAIL]`). A single redirect captures the full transcript. Only `[install-failed]` goes to **stderr** since it's a real failure event.

### Effects in detail

- **Default PR lane** (`./builder.cmd check-externals:run`): both markers cause the file's `depends()` call to be bypassed. Stdout shows `[skip-install] <path>: <reason>` or `[disable] <path>: <reason>` so the bypass is visible in CI logs. Packages stay uninstalled; their contract rows show `[SKIP] package not installed in engine env` (unless paired with `# contract-check: ignore` on the imports, in which case there's no contract row at all, see the surya/trocr pattern below).
- **Nightly cron lane** (`./builder.cmd check-externals:run --install-all`):
  - `skip-install`-marked files: marker is **ignored**. Stdout shows `[install-all] <path>: bypassing skip-install marker`, then `depends()` is called. Most succeed; contracts get verified.
  - `disable`-marked files: marker is **honoured**. Stdout shows the same `[disable]` line as the PR lane. `--install-all` does not override `disable`, that's the whole point of the stronger marker.

### `[install-failed]` (stderr)

When `depends()` raises for a file that was attempted (i.e., NOT `disable`d AND either unmarked or `skip-install` + `--install-all`), the framework prints one stderr line and moves on:

```text
[install-failed] /path/to/requirements_kokoro.txt: RuntimeError: uv pip install error: ...
```

So is a file the run can no longer read, and one that differs after its install from what the run read before it judged its markers (`RuntimeError: the file changed or went away during its install`): `depends()` skips a file it cannot find, so its normal return alone does not say the file was installed. The run reads each file once and judges its markers from those bytes. The engine reads the file again to install it, so a marker written after the run's read takes effect on the next run; in this one the file is that `[install-failed]` row, also when the engine refused it. In the run, as after its other install failures, the file's components are still checked against what the engine's packages hold: those rows are results on the packages installed, not on the changed file. Such a file, when the engine refused it, is the exception: it is not handed to a process of its own, it never went into the engine's packages, and its node runs with other versions, so the run reports its components' packages as not installed (each a `[SKIP]` row, or a `[FAIL]` row with `--fail-on-missing`), as a process of its own does when it cannot install its file. A selected component that holds such a file and another file the run let through is also one `[FAIL] <tree>/<component>` row: the other file's packages read as not installed with it. A component that also holds a file handed on is checked by that file's process. A process of its own gets the sha256 of the bytes the engine refused (a hidden `--refused-digest`) and installs the file only while it holds them: a file changed after that refusal is that `[install-failed]` row there too, its markers not judged, and so is one that changes during its install; none of the file's packages is then checked (the same rows). What it installs is the file the engine refused, so the engine puts it in that process's own folder, which no other process reads. The engine reads the file once more inside `depends()`: a file that changes at that moment into one that resolves would go into the engine's packages. The check assumes a checkout that holds still while it runs, as CI's does.

The run lists the components once, before it reads the requirements files or installs anything, and checks those. A component that appears while it installs, and holds a check that `--package`, `--requirements` and `--pattern` select, is one `[FAIL] <component>: appeared while the run installed; none of its checks ran` row. A listed component whose folder went away while it installs is one `[FAIL] <component>: went away while the run installed` row, whatever the filters: nothing is left to read its checks from. Run the check again once the tree holds still.

This is the drift signal for the install layer itself. If a previously-installable file starts failing, the `[install-failed]` line appears in nightly logs and we can act. Files with fundamental conflicts should use `disable` precisely so they never reach this branch, `[install-failed]` lines are reserved for unexpected failures.

### `[own-folder]` (stdout)

A node whose file needs other versions of the engine's own packages (the base set: its baseline, the shared core, `ai`'s and rocketlib's files) does not resolve under the engine's versions. A run with that node gets a folder of its own, first on its import path, with the versions that node needs (agent_crewai's range `crewai>=1.14.1,<2` holds httpx, aiofiles and json5 below the engine's). The framework checks such a file in an engine process of its own:

```text
[own-folder] /path/to/nodes/src/nodes/agent_crewai/requirements.txt: does not resolve under the engine's versions: Failed to compile constraints: ...
```

- The run installs each file it installs as the builder installs a test run's packages (`depends(<file>, shared=True)`): into the engine's packages, or the engine refuses it. The run's process never gets a folder, and keeps the engine's versions for every component it checks.
- A file is an `[own-folder]` row when three things hold: the engine refused it because its compile with the engine's versions failed (`it does not resolve under the engine's versions`), the resolver's verdict on that compile is that no versions satisfy it (`unsatisfiable`; when a compile from the wheel cache alone failed and the engine compiled again with the network, the verdict of that last compile, not the cache's; when the engine names the node in a conflict, the verdict of the compile it refused, not of the probe that named it), and the engine's own set compiles alone. Any other failure (the engine's own set, a compile that cannot reach the index, also after one from the wheel cache alone found no versions, files that kept changing, an install after a good compile, even one whose resolution finds no versions) stays an `[install-failed]` row. So does a refusal whose text lost the verdict: the engine keeps only the last 300 characters of uv's output.
- After its own checks, the run starts `engine cli.py <its arguments> --own-folder <file> --counts-file <tmp>` once per such file whose component holds a check that `--package`, `--requirements` and `--pattern` select. That process installs the file as any process with no folder of its own does, so the engine gives it the folder, and checks the components the run handed on with the file, each with the packages selected there (a hidden `--components-file`), against that resolve's pins. It refuses to start (code 2) when one of them no longer holds the file, or its contract changed after the run selected its checks (a digest of the contract comes with it), or the list is not one a run writes; started by hand, without that list, it checks the components that hold the file. Each such file prints a compile error in the run; one handed on prints one more in its process, which then compiles that file's own resolve.
- The summary adds the counts of those processes. One that ends with a code other than 0 or 1, or without counts it wrote, is one `[FAIL] <file>: the process that checks it in its own folder ended with code N` row. One the system does not start (its process, or its temporary folder and files) is one `... could not be started: <error>` row; the run goes on to its other files. One that cannot install its file prints `[install-failed]` and checks none of its packages: each is a `[SKIP]` row, or a `[FAIL]` row with `--fail-on-missing`, as a package not installed. So does one whose file differs after its install from what it read first, before it judged the markers and its components (the engine skips a file it cannot find), and one whose file, when it first reads it, no longer holds the bytes the engine refused in the run (`--refused-digest`): that one installs nothing and judges no marker. Either still reports the components it listed before the install.
- That process holds only that file's resolve. A selected component with more than one requirements file the run let through to an install (a `disable` file, or a `skip-install` file without `--install-all`, does not count; the run reads its own record of what it let through, not the markers again), one of them such a file, is one `[FAIL] <tree>/<component>` row of the run: the packages of its other files would not be checked against the engine's versions. Today each node holds one file, and the files of `ai/common` all resolve.
- A component holds a file in its folder or below it, a file in a folder above it, and a file its tree names; a `requirements.txt` link holds by where the link stands, not where its target lies. A refused file that no component holds is one `[FAIL] <file>` row of a run with no `--package`, `--requirements` or `--pattern`: no process of its own would check it.

### What's currently marked (9 files)

| Marker | File | Why marked | Paired `# contract-check: ignore` on imports? |
| ------ | ---- | ---------- | --- |
| `disable` | `packages/ai/src/ai/common/models/ocr/requirements_surya.txt` | `opencv-python-headless==4.11.0.86` transitive pin | Yes: 3 imports in `surya.py` |
| `disable` | `packages/ai/src/ai/common/models/ocr/requirements_trocr.txt` | `opencv-python<4.5.4.62` transitive pin (via craft-text-detector) | Yes: 1 import in `trocr.py` |
| `skip-install` | `packages/ai/src/ai/common/models/audio/requirements_kokoro.txt` | ~200 MB audio model deps | No: verified on nightly |
| `skip-install` | `packages/ai/src/ai/common/models/audio/requirements_whisper.txt` | ~400 MB ASR deps (ctranslate2, av, onnxruntime) | No |
| `skip-install` | `packages/ai/src/ai/common/models/gliner/requirements_gliner.txt` | ~300 MB NER deps + mecab C compile | No |
| `skip-install` | `packages/ai/src/ai/common/models/ocr/requirements_doctr.txt` | ~50 MB OCR engine on top of torch | No |
| `skip-install` | `packages/ai/src/ai/common/models/ocr/requirements_easyocr.txt` | ~150 MB OCR engine + CRAFT detector | No |
| `skip-install` | `packages/ai/src/ai/common/models/transformers/requirements_sentence_transformers.txt` | ~100 MB embedding loader | No |
| `skip-install` | `packages/ai/src/ai/common/models/vision/requirements_vision.txt` | ~50 MB vision embeddings | No |

The `disable` files are paired with import-line ignores because they will *never* be installable, verifying their contracts would always SKIP and add noise. The `skip-install` files keep their imports unmarked because nightly `--install-all` installs them and can actually verify the contracts.

### When to add a new marker

Use **`skip-install`** when:

- A new `requirement*.txt` file whose install costs >100 MB AND whose package is feature-opt-in (consumer code only loads it on demand).
- You want PR-lane speed but nightly verification.

Use **`disable`** when:

- A file whose checks cannot hold even in a folder of its own: its install fails there too (the process the run starts for it prints `[install-failed]`), or what it installs there is not what its code runs with (typically a transitive opencv/torch/numpy pin that a runtime shim overrides), AND that isn't going to change. A file that only conflicts with the engine's pinned constraints needs no marker: the run checks it in a process of its own (`[own-folder]`), and `disable` would drop those checks.
- You've confirmed the consuming code handles the package being absent (typically via try/except), so contract verification is meaningless without install.
- **Also add `# contract-check: ignore` on every import of that package's modules** so the framework doesn't try to verify a contract whose dependency is permanently absent.

When in doubt: don't mark it. The lost coverage is real; the install cost is amortized by uv's cache after the first run on each CI agent.

## Auto-extracted vs manifest: the trust gradient

The framework has two sources of contract entries, and they earn different levels of CI authority:

| Source | Origin | On construction success | On construction failure |
| ------ | ------ | ----------------------- | ----------------------- |
| **Auto-extracted** | AST walker guesses from `x = callable(...); x.foo(...)` patterns | `OK`: full chain coverage | **`SKIP`**: "framework guessed, guess didn't pan out" |
| **Manifest** | Maintainer wrote `HeavyClass(...)` in `external_contracts.py` | `OK`: assertion holds | **`FAIL`**: "maintainer asserted this works and it doesn't" |

The reasoning: auto-extracted entries are best-effort. The AST treats any `x = something(...); x.attr(...)` shape as a possible SDK pattern, including things that aren't classes (`sqlalchemy.create_engine`, `transformers.pipeline`, `doctr.models.ocr_predictor`, all factory *functions*). When the framework can't fabricate args that satisfy the callable, that's not real upstream drift, it's the framework being too aggressive. Failing CI on a guess that didn't work out trains everyone to ignore the lane.

Manifest entries are different. When you write a `HeavyClass` in `external_contracts.py`, you're asserting three things:

1. The qualname is a real class.
2. It can be constructed with the given expression without I/O.
3. The constructed instance has every declared chain.

If any of those breaks, **something the maintainer signed off on is no longer true**, exactly the signal the framework exists to produce. Hard fail.

Two safety rails enforce the distinction:

- **`inspect.isclass` gate.** The runner refuses to `eval()` the construct expression at all unless the target is a real class. Catches factory-function false positives before they can do real I/O. Applies to both auto-extracted and manifest entries (a manifest entry with the wrong qualname gets a clear "not a class" error).
- **Restricted `eval` builtins.** Construction runs with builtins locked to a whitelist of pure data constructors. A `construct` string can't reach `open`, `__import__`, or `exec`, so a typo or a bad manifest can't drive I/O through the eval.
- **Source-tagged demotion.** Auto-extracted entries carry a `source='<file>:<line>'` marker. The CLI dispatch checks for that marker and downgrades any construction failure to `SKIP`. Manifest entries leave `source=''`, so failures pass through as `FAIL`.

**Implication for contributors:** if you want a chain check to be a hard CI requirement, add a manifest entry for it. If you just want the framework to verify it when it can, leave the AST to do its job.

## Manifest file shape

All manifests look like this:

```python
from contract_checks.manifest import ComponentManifest

MANIFEST = ComponentManifest(
    # zero or more of each field below
)
```

The framework looks for the module-level `MANIFEST` variable. If the file isn't present, the contract is the auto-extracted one.

### Heavy class (for SDK clients)

Use when the SDK populates client attributes in `__init__` and you want to lock down which attributes your code uses:

```python
from contract_checks.manifest import ComponentManifest, HeavyClass

MANIFEST = ComponentManifest(
    heavy_classes=(
        HeavyClass(
            qualname='somesdk.Client',
            construct='Client(api_key="x")',  # MUST be side-effect-free
            attr_chains=(
                'users.list',
                'users.get',
                'projects.create',
            ),
        ),
    ),
)
```

Rules for `construct`:

- It is `eval()`'d in a namespace holding the imported class plus a whitelist of pure data-constructor builtins (`set`, `dict`, `list`, `bytes`, …). `open`, `__import__`, `exec`, and the like are not reachable.
- It MUST not hit the network or touch the filesystem. If your SDK can't be constructed without I/O, leave out the heavy-class entry, class-level coverage is better than no coverage.
- The framework wraps the eval in a 2-second timeout. A timeout means "the manifest is wrong, the construction is doing something."

### Version-gated entry (`applies_when`)

Use when a symbol only exists on certain versions of a package, the check is skipped (not failed) when the installed version doesn't match. Specifier syntax is PEP 440 (`<2.0`, `>=1.0,<2.0`, `~=1.4`, etc.).

```python
from contract_checks.manifest import ComponentManifest, ImportRequirement

MANIFEST = ComponentManifest(
    imports=(
        # OCRDataframe was removed in img2table 2.0
        ImportRequirement(
            module='img2table.ocr.data',
            symbols=('OCRDataframe',),
            applies_when='<2.0',
        ),
        # OCRData was added in img2table 2.0
        ImportRequirement(
            module='img2table.ocr._types',
            symbols=('OCRData',),
            applies_when='>=2.0',
        ),
    ),
)
```

Output rows for entries that don't apply look like:

```text
[SKIP] nodes/ocr/img2table: img2table.ocr.data: applies_when='<2.0', installed=2.0.0
```

**Manifest entries replace auto-extracted entries** when they target the same module (for `ImportRequirement`) or qualname (for `HeavyClass`). So adding a version-gated `ImportRequirement(module='img2table.ocr.data', ...)` correctly overrides the unconditional version the AST would otherwise emit.

`applies_when` is available on `ImportRequirement`, `AnyOf`, and `HeavyClass`. Available specifier operators: `==`, `!=`, `>=`, `<=`, `>`, `<`, `~=`, and comma-joined ranges. Malformed specs fail loudly at manifest-load time.

### Any-of (for non-version fallbacks)

Use when two interchangeable libraries can satisfy the same import, e.g., `cryptography` OR `pycryptodome`. For pure version splits, prefer two `ImportRequirement` entries with `applies_when` over `AnyOf`, they read more like a changelog.

```python
from contract_checks.manifest import AnyOf, ComponentManifest, ImportRequirement

MANIFEST = ComponentManifest(
    any_of_imports=(
        AnyOf(
            alternatives=(
                ImportRequirement(module='cryptography.hazmat.primitives.ciphers'),
                ImportRequirement(module='Crypto.Cipher'),  # pycryptodome
            ),
        ),
    ),
)
```

The test passes if **at least one** alternative resolves.

### Skip packages

Use to drop a whole top-level package from the contract, e.g., when the AST detects it but you know it's optional / dynamically loaded:

```python
MANIFEST = ComponentManifest(
    skip_packages=frozenset({'some_optional_package'}),
)
```

For single imports, the inline `# contract-check: ignore` comment is usually a better choice (the *why* lives next to the code).

## Adding a new tree to scan

Edit [`tools/contract_checks/src/contract_checks/trees.py`](src/contract_checks/trees.py) and append one `Tree` entry to `SCANNED_TREES`:

```python
(
    Tree(
        name='my-new-tree',
        root=REPO_ROOT / 'path' / 'to' / 'python' / 'source',
        internal_packages=frozenset({'my_internal_package'}),
    ),
)
```

No other change is needed, the CLI's tree iteration loop picks up the new entry automatically on the next run, and the install hook recursively finds every `requirement*.txt` under `root` on its own. A file outside `root` that the tree's code needs goes in the entry's `requirements`: the run installs it with the others, and every component of the tree holds it.

## Reading CI output

Failures take the form:

```text
<tree>/<component>/<package>: <what was checked>: <how it failed>
```

For example:

```text
nodes/somenode/somelib: somelib.helpers: symbol 'OldClass' not found in module 'somelib.helpers'
nodes/twelvelabs/twelvelabs: twelvelabs.TwelveLabs [twelvelabs_driver.py:51]: \
    attribute chain 'indexes.create' broke at .create (walked: .indexes, \
    construct: 'TwelveLabs(api_key="x")')
```

Both name the upstream symbol that drifted and the file/line where your code uses it.

Skipped checks (yellow, non-failing) look like this, emitted when the package isn't installed, or when an entry's `applies_when` doesn't match the installed version:

```text
[SKIP] nodes/ocr/img2table: img2table.ocr.data: applies_when='<2.0', installed=2.0.0
[SKIP] nodes/twelvelabs/twelvelabs: twelvelabs: package not installed in engine env
```

## The matplotlib guard

Every process that checks, the run and each process of its own (`[own-folder]`), starts with `matplotlib_guard.install()`. It is the first statement of `main()`, before any third-party import.

**Why.** Since matplotlib 3.10, `matplotlib.ft2font` is a pybind11 module with a C++ `__getattr__`. For a name it does not know it throws a C++ exception, which pybind11 turns into an `AttributeError`. In the Linux engine that step aborts the process, because the engine's C++ runtime is not the one the wheel was built for (measured in #3067). Python asks a module for `__path__` each time a name is imported from it (in matplotlib 3.10.0 and 3.10.3, as soon as the module is created). So the first check whose library reached such an import ended the run before its summary line, with the rest of its components unchecked (#4523).

**What it does.** It removes the module's `__getattr__` while the module loads. Python then answers for an unknown name itself, with an ordinary `AttributeError`. The module is still matplotlib's own, loaded from the same file, in the engine's packages or in the folder of a process of its own. No other module is touched. The guard lives only in the processes of this framework: the engine and the nodes run without it.

**What it costs.** The names its `__getattr__` served read as missing in these processes. They are the integer constants matplotlib 3.10 deprecated (`KERNING_DEFAULT`, `LOAD_NO_HINTING`, and the like), so a row that fails on one of them names a use of a deprecated name.

**What it does not cover.** The guard removes one place where the module throws. Any other C++ exception from a wheel built this way still aborts the Linux engine. Measured: with the guard on, a font file that FreeType cannot open ends the process when matplotlib reads it. Read in matplotlib's code: it reads every font file of the machine when it has no font list cached.

**What it hides.** The run no longer shows that a library reaches `ft2font`. In a pipeline on the Linux engine such a library still aborts the process, unless the code that loads it keeps that import from happening, as the `ai` package does for three libraries (next paragraph).

**Why not only the product's way.** The `ai` package puts an empty `matplotlib.pyplot` in `sys.modules` before it loads rfdetr or MediaPipe (`stub_matplotlib_pyplot()`), and marks `doctr.utils.visualization` absent before it loads docTR. Measured with matplotlib 3.11.2 and docTR 1.1.0: those two markers alone also take the run to its summary, with the same counts. They close the ways in that are known. The nightly run installs the releases of the day, and a library that reaches `ft2font` another way would end the whole run again, with no row to name it: with an empty `pyplot` and an empty `figure`, 14 of the 18 other matplotlib parts tried still abort the engine (`font_manager`, `text`, `axes`, `backends.backend_agg`, ...). The guard covers every import of a name from `matplotlib.ft2font`, whichever library makes it. Its price: a check loads matplotlib's drawing modules, which the product keeps from loading.

**When it can go.** When the Linux engine and the wheels share one C++ runtime, so that `import matplotlib.pyplot` passes in the engine without the guard.

## Architecture (one screen)

```text
tools/contract_checks/
├── README.md                    ← you are here
├── cli.py                       ← thin entry: `engine cli.py --tree=… --package=…`
├── requirements.txt             ← empty; framework uses stdlib only
├── scripts/
│   └── tasks.js                 ← `check-externals:run`, `check-externals:test`
├── src/
│   └── contract_checks/         ← the framework package
│       ├── trees.py             ← which trees to scan + which packages are "internal"
│       ├── extractor.py         ← AST walker + data-flow tracking
│       ├── manifest.py          ← per-component override schema (ImportRequirement, HeavyClass, AnyOf, ...)
│       ├── engine_env.py        ← wraps depends.ensure_constraints() and depends()
│       ├── runner.py            ← pure verify_* functions; no pytest dep
│       ├── matplotlib_guard.py  ← keeps an import from `matplotlib.ft2font` from aborting the engine (see above)
│       └── cli.py               ← CLI dispatcher
└── test/
    ├── conftest.py              ← sys.path bootstrap so `from contract_checks.X import ...` works
    ├── test_extractor.py              ← framework unit tests
    ├── test_runner.py                 ← framework unit tests
    ├── test_own_folder.py             ← the run and the process of its own for a file that does not resolve
    ├── test_matplotlib_guard.py       ← the guard, in the run and in a process of its own
    └── test_rows_file.py              ← the failure rows CI makes its warnings from
```

## CI lanes

Defined in [.github/workflows/check-externals.yml](../../.github/workflows/check-externals.yml). **Phase 1 posture: failures surface as GitHub Actions `::warning::` annotations only, non-blocking, no auto-issue yet.**

- **PR lane** (`check-externals:run`): runs on every PR touching `packages/**`, `nodes/**`, or `tools/contract_checks/**`. `continue-on-error: true` (non-blocking) during the stabilization period. `[FAIL]` / `[install-failed]` rows are surfaced as warning annotations.
- **Nightly lane** (`check-externals:run --rebuild-cache --install-all`): runs at 03:00 UTC against freshly-resolved constraints with every bundle installed. Same warning-only posture. The auto-issue-on-failure step is written but **commented out**, when enabled in a later phase it files a `check-externals,bug` issue, mirrored to Discord via `.github/workflows/discord-issues.yml`.

Both lanes set `CHECK_EXTERNALS_ROWS_FILE`. The checker then also writes each `[FAIL]` and `[install-failed]` row to that file, one per line (line breaks inside a row are printed as `\n`), and so does a process of its own. The `Annotate failures` step (`scripts/ci/externals-report.mjs`) makes a warning of each row and lists them in the job summary, up to its size limit (the job log has them all). GitHub shows only 10 warnings of a step, so with more rows the tenth says how many are in the summary alone.

Run the framework's own unit tests with `./builder.cmd check-externals:test` (not yet a separate CI job).

## Common questions

**Q: My PR is red on `check-externals` and I didn't change any imports.**
A: Upstream shipped a breaking change. The failure message names the package and symbol. Either update the consuming code, add an `applies_when` manifest entry pinning the symbol to the version where it exists, add an `any_of` group, or pin the package version in the relevant `requirements.txt`.

**Q: The lane says my heavy-class construction timed out.**
A: Your SDK's `__init__` is doing I/O. If this is an **auto-extracted** entry (the message includes `[auto-extracted from <file>:<line>]`), the row is already a `SKIP` and doesn't block CI, nothing to do unless you want chain coverage, in which case add a manifest entry with safer dummy args. If it's a **manifest** entry, either find a constructor invocation that doesn't hit the network and update the `construct` field, or remove the heavy-class entry (you'll lose chain coverage but keep import coverage).

**Q: The lane reported `<package>.<thing> is a <type>, not a class`.**
A: Either auto-extraction guessed wrong (the thing is actually a factory function, `create_engine`, `pipeline`, etc.) and the row is harmlessly a `SKIP`, or your manifest's `qualname` points at a function instead of a class. For the function case, use an `ImportRequirement` for the symbol instead of a `HeavyClass`, the framework will verify the symbol resolves without trying to construct anything.

**Q: I added a new node, do I need a manifest?**
A: Usually no. Run `./builder.cmd check-externals:run --pattern=<your-node>` locally. If everything's green, you're done. (`--pytest-pattern=` still works as an alias for muscle memory, but `check-externals:run` no longer runs through pytest.)

**Q: How do I disable the framework for a specific import I know is optional?**
A: Add `# contract-check: ignore` on the same line as the import. Add a short reason after, it'll save the next maintainer a trip to `git log`.

**Q: Why doesn't `check-externals:run` go through pytest?**
A: It used to, but pytest only contributed parametrization and skip-on-missing semantics, things the [CLI](cli.py) implements directly in ~150 lines. Removing the pytest layer made the failure framing honest ("checks" not "tests") and dropped a dependency from the run path. `check-externals:test` *does* use pytest, that lane runs real unit tests against the framework's own code.
