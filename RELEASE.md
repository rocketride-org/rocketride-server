# Release Process

This document describes the automated release pipeline for the RocketRide Engine monorepo. All releases are driven by GitHub Actions workflows and require no manual artifact creation.

## Table of Contents

- [Overview](#overview)
- [Packages](#packages)
- [Branching Strategy](#branching-strategy)
- [Prereleases](#prereleases)
- [Stable Releases](#stable-releases)
- [Version Management](#version-management)
- [Release Notes](#release-notes)
- [Tags and GitHub Releases](#tags-and-github-releases)
- [Registry Publishing](#registry-publishing)
- [Build Matrix](#build-matrix)
- [Troubleshooting](#troubleshooting)

## Overview

The release pipeline consists of two workflows:

| Workflow | Trigger | Purpose |
|----------|---------|---------|
| **Prerelease** (`.github/workflows/prerelease.yaml`) | On successful `develop` CI (`workflow_run`) or manual dispatch | Build and publish GitHub prereleases (one per package) |
| **Release** (`.github/workflows/release.yaml`) | Push to `main` | Build, publish to registries, and create stable GitHub Releases |

Both workflows build the full project across three platforms (Linux, Windows, macOS), run tests, and package artifacts. The key difference is that nightly creates prereleases on GitHub only, while the release workflow publishes to external registries (npm, PyPI, VS Code Marketplace) and creates stable GitHub Releases.

## Packages

The monorepo produces five independently versioned and released packages:

| Package | Description | Version Source | Registry |
|---------|-------------|----------------|----------|
| **Server** | Core RocketRide engine binaries | `package.json` (root) | GitHub Releases only |
| **TypeScript Client** | Node.js/browser SDK | `packages/client-typescript/package.json` | [npm](https://www.npmjs.com/package/rocketride) |
| **Python Client** | Python SDK | `packages/client-python/pyproject.toml` | [PyPI](https://pypi.org/project/rocketride/) |
| **MCP Client** | Model Context Protocol integration | `packages/client-mcp/pyproject.toml` | [PyPI](https://pypi.org/project/rocketride-mcp/) |
| **VS Code Extension** | Visual Studio Code extension | `apps/vscode/package.json` | [VS Code Marketplace](https://marketplace.visualstudio.com/) and [Open VSX](https://open-vsx.org/) |

### Package Artifacts

Each package produces specific artifacts during the build:

**Server** (per platform):
- `rocketride-server-v{version}-win64.zip`: Windows x64 binary archive, debug symbols (`*.pdb`) included
- `rocketride-server-v{version}-win64.manifest.json`: Build manifest with content hash
- `rocketride-server-v{version}-linux-x64.tar.gz`: Linux x64 binary archive
- `rocketride-server-v{version}-linux-x64.manifest.json`: Build manifest
- `rocketride-server-v{version}-darwin-arm64.tar.gz`: macOS ARM64 binary archive
- `rocketride-server-v{version}-darwin-arm64.manifest.json`: Build manifest

**TypeScript Client:**
- `rocketride-{version}.tgz`: npm package tarball

**Python Client:**
- `rocketride-{version}-py3-none-any.whl`: Python wheel
- `rocketride-{version}.tar.gz`: Python source distribution

**MCP Client:**
- `rocketride_mcp-{version}-py3-none-any.whl`: Python wheel
- `rocketride_mcp-{version}.tar.gz`: Python source distribution

**VS Code Extension:**
- `rocketride-{version}.vsix`: VS Code extension package

## Branching Strategy

```
feature/* ──┐
bugfix/*  ──┼──> develop ──> stage ──> main
hotfix/*  ──┘                  │         │
                               │         │
                        Nightly builds   Stable releases
                        (prereleases)  (registry + GitHub)
```

- **`develop`**: Integration branch. All feature and bugfix branches merge here. No prereleases are built from this branch.
- **`stage`**: Prerelease stabilization branch. Changes are promoted from `develop` to `stage` once they are ready to be validated. Nightly prereleases are built from this branch, so a broken commit on `develop` cannot leak into a prerelease.
- **`main`**: Stable release branch. When `stage` is merged into `main`, the release workflow triggers automatically.
- **`feature/*`**, **`bugfix/*`**, **`hotfix/*`**: Short-lived branches that merge into `develop` via pull request.

## Prereleases

**Workflow:** `.github/workflows/prerelease.yaml`

**Trigger:** Runs automatically on every successful `develop` CI run (`workflow_run` on the CI workflow), or can be triggered manually via the GitHub Actions UI (`workflow_dispatch`). A successful CI run for a push to `stage` runs only the build and the [engine cache](#engine-cache) publish.

### What happens

1. **Initialize**: Extract current versions from all package files.

2. **Build**: Compile and test the full project on all three platforms in parallel:
   - Ubuntu 22.04 (Linux x64)
   - Windows Server 2022 (Windows x64)
   - macOS 14 (ARM64)

3. **Clean up previous prereleases**: Delete all existing GitHub Releases and tags with the `-prerelease` suffix. This ensures stale prereleases from previous versions are removed.

4. **Create prereleases**: Create five separate GitHub Releases, one per package, each marked as a prerelease:

   | GitHub Release | Tag |
   |----------------|-----|
   | Prerelease -- Server {version} | `server-v{version}-prerelease` |
   | Prerelease -- TypeScript Client {version} | `client-typescript-v{version}-prerelease` |
   | Prerelease -- Python Client {version} | `client-python-v{version}-prerelease` |
   | Prerelease -- MCP Client {version} | `client-mcp-v{version}-prerelease` |
   | Prerelease -- VS Code Extension {version} | `vscode-v{version}-prerelease` |

### What does NOT happen

- Prereleases are **not** published to any external registry (npm, PyPI, VS Code Marketplace). They are only available as downloadable artifacts on the GitHub Releases page.
- Each nightly run **replaces** the previous prerelease for the same version. There is only ever one prerelease per package version at any given time.

### Downloading nightly builds

Visit the [Releases page](https://github.com/rocketride-org/rocketride-server/releases) and look for releases tagged with `-prerelease`. These contain the latest builds from the `stage` branch.

### Engine cache

`builder engine:build` skips compiling the C++ side when the same C++ sources were built before. It computes one signature over what the engine and the C++ node libraries are compiled from (the engine's sources and CMake files with their test trees, the vcpkg manifest, ports, triplets and version, `packages/java` and the Java version the root `package.json` names, and the whole folder of every node that has a `CMakeLists.txt`) and looks in the `engine-cache` release for `rocketride-engine-<hash>-<platform>.manifest.json` and its `.tar.gz` / `.zip`, where `<hash>` is the first 16 hex characters of the signature. Python is no part of the signature: a change to `packages/rocketlib`, `packages/ai` or a Python node downloads the same engine.

A bundle holds the compiled engine, the C++ node libraries and the runtime the engine starts with (the Python runtime of the vcpkg tree, the JRE and jars, the compiler's runtime libraries), and nothing else. `server:build` stages rocketlib, pip, the ai modules and the nodes around it from the checkout, whether the engine was compiled or downloaded. `--nodownload` skips the cache, and so does a `--cmake-config` other than `Release`: the cached engines are all `Release`.

`builder engine:test` packs the bundle of an engine it compiled, then runs `core_tests` and `infra_tests` on it; an engine that came from the cache is not tested again. In CI the build job uploads each bundle that passed, and the `engine-cache` job of `ci.yml` publishes them (`scripts/release/engine-cache-publish.mjs`), keeping the 50 most recently used signatures: a signature's last upload or the last download a run saw, recorded in each asset's label. The release is an internal CI cache: a prerelease, never "latest", and not something to install from. A run of this repository's own branches publishes to it; a pull request from a fork has a read-only token and only downloads.

## Stable Releases

**Workflow:** `.github/workflows/release.yaml`

**Trigger:** Automatically runs when commits are pushed to the `main` branch (typically via a merge from `stage`).

### What happens

1. **Initialize**: Extract current versions from all package files.

2. **Build**: Compile and test the full project on all three platforms in parallel (same as nightly).

3. **Publish**: Each package is processed independently with `fail-fast: false`, meaning one package failure does not block the others. For each package:

   a. **Check if already released**: If the git tag (e.g., `server-v1.0.3`) already exists, the package is skipped entirely. This makes the workflow fully idempotent.

   b. **Publish to registry**: Push the package to its external registry. Each registry publish includes a check to skip if the version already exists:
      - TypeScript Client → `npm publish` to npmjs.org
      - Python Client → `twine upload` to PyPI
      - MCP Client → `twine upload` to PyPI
      - VS Code Extension → `vsce publish` to VS Code Marketplace and `ovsx publish` to Open VSX
      - Server → No registry publish (binaries are distributed via GitHub Releases only)

   c. **Create git tag**: Tag the commit (e.g., `server-v1.0.3`).

   d. **Create GitHub Release**: Create a GitHub Release with the tag, release notes sourced from `CHANGELOG.md` (see [Release Notes](#release-notes)), and the package artifacts attached.

### Idempotency

The release workflow is designed to be fully idempotent:

- If a git tag already exists for a package version, that package is **skipped entirely**: no registry publish, no GitHub Release creation.
- If a version already exists on a registry (npm, PyPI, Marketplace) but the git tag does not exist, the registry publish step is skipped but the GitHub Release is still created.
- Running the release workflow multiple times with the same versions produces the same result as running it once.

### Independence

Each package is published independently:

- If the Python Client publish fails, the TypeScript Client, Server, and all other packages are unaffected.
- Partial failures can be resolved by fixing the issue and re-running the workflow (or pushing a new commit to `main`). Already-published packages will be skipped automatically.

## Version Management

### Where versions live

| Package | File | Field |
|---------|------|-------|
| Server | `package.json` (root) | `version` |
| TypeScript Client | `packages/client-typescript/package.json` | `version` |
| Python Client | `packages/client-python/pyproject.toml` | `project.version` |
| MCP Client | `packages/client-mcp/pyproject.toml` | `project.version` |
| VS Code Extension | `apps/vscode/package.json` | `version` |
| MCP Registry listing | `server.json` | `version` |

`server.json` must equal the root `package.json` version. The `Validate server.json` check fails a pull request where they differ, so a version bump must also edit `server.json`.

### How to release a new version

1. **Bump the version** in the appropriate file(s) on the `develop` branch.
2. **Cut the changelog** in the *same* pull request, so the cut rides the normal `develop → stage → main` promotion:
   ```bash
   # Move the entries of changelog.d/ into [Unreleased] and delete their files.
   node scripts/release/collect-changelog.mjs

   # Add the commit history below them. Hand-written entries are preserved. It lists
   # every feat, fix, perf, refactor and style commit, so delete the lines of changes
   # that have an entry above.
   node scripts/release/generate-unreleased.mjs origin/main origin/stage

   # Archive [Unreleased] -> [<server-version>] - <today> and open a fresh [Unreleased].
   node scripts/release/cut-changelog.mjs            # uses the root package.json version + today
   # or pin explicitly:  node scripts/release/cut-changelog.mjs 3.2.0 2026-06-05
   ```
   Give this pull request a `release:` title: the **Changelog entry** check lets it edit `CHANGELOG.md`. The cut refuses to run while entries are left in `changelog.d/`. Do not skip the second command either. The v3.4.0 cut came out **empty** because nothing had been added to `[Unreleased]` since 8 June, which would have shipped blank release notes for all five packages across 445 commits.
   This is what makes the stable GitHub Release notes scoped to the release (see [Release Notes](#release-notes)). Do this in the version-bump PR, **never** auto-commit a cut to `main` from CI (it would re-trigger the release workflow and diverge `main`'s changelog from `develop`).
3. **Commit and push** to `develop`, then **merge `develop` into `stage`** once the change is ready to be validated:
   ```bash
   git checkout stage
   git merge develop
   git push origin stage
   ```
   The next nightly build will create a prerelease with the new version from `stage`.
4. **Verify the prerelease** by downloading artifacts from the GitHub Releases page.
5. **Promote `stage` to `main`** — see [Promoting stage to main](#promoting-stage-to-main) below. A plain `git merge stage` will not work.
6. The release workflow triggers automatically and publishes all packages with new versions.
7. **Publish to the MCP Registry** if the release changed the server version: run "Publish to MCP Registry" (`.github/workflows/publish-mcp-registry.yml`) on `main` from the GitHub Actions UI. See [MCP Registry](#mcp-registry).
8. **Merge the back-merge PR.** `release-backmerge` opens one automatically once the release succeeds. Until it lands, `develop` still carries the old version numbers and the nightly prereleases publish *below* the shipped stable line.

### Promoting stage to main

**A direct `stage → main` merge does not work, and the reason is structural.** Past releases were squash-merged into `main`, so `main` and `stage` share almost no commits. Git treats nearly everything as divergent: the July 2026 attempt produced **105 conflicts**, none of them real. This gets worse with every squashed release.

Until that is changed, promote through a dedicated branch whose *content* is `stage` and whose *parent* is `main`:

```bash
git fetch origin main stage
git checkout -B release-to-main-<version> origin/main
git read-tree -u --reset origin/stage      # working tree becomes stage's, parent stays main
git commit -m "release: v<version> — stage → main"
git push -u origin release-to-main-<version>
# then open a PR against main
```

**Before doing this, confirm nothing on `main` is about to be dropped** — `main` may hold hotfixes that never came back:

```bash
# Files that exist on main but not on stage. Each one needs an explanation.
git diff --diff-filter=D --name-only origin/main origin/stage

# Spot-check the files past hotfixes touched; identical output means stage already has the fix.
git diff origin/main:<path> origin/stage:<path>
```

In the v3.4.0 promotion this surfaced `nodes/src/nodes/tool_falkordb/`, present on `main` and absent from `stage` — deliberately reworked into `graph_falkordb`, so dropping it was correct. Verify, do not assume.

### If the release train stalls

`Release` only fires on a push to `main`, and the `stage → main` cut is a manual pull request. Nothing breaks when it is skipped: `develop → stage` keeps flowing and prereleases keep publishing, so a stalled train is indistinguishable from a healthy one. In July 2026 that ran for 15 days with 445 commits on `stage`.

The `release-stall-check` workflow now measures the gap on weekdays and opens a tracking issue past 7 days or 50 commits. It closes the issue when `main` catches up.

### Releasing a single package

Because each package is versioned independently, you can release a single package by bumping only its version. For example, to release a new TypeScript Client version without releasing the Server:

1. Bump only `packages/client-typescript/package.json` → `version`
2. Merge to `main`
3. The release workflow creates a new `client-typescript-v{version}` release; all other packages are skipped because their tags already exist.

### Version conventions

- Follow [Semantic Versioning](https://semver.org/) (MAJOR.MINOR.PATCH).
- Bump MAJOR for breaking API changes.
- Bump MINOR for new features that are backward compatible.
- Bump PATCH for backward-compatible bug fixes.

## Release Notes

GitHub Release bodies are sourced from `CHANGELOG.md` by the **Set release body** step in `.github/workflows/_release.yaml`. The **Create GitHub release** step keeps `generate_release_notes: false`, so the curated CHANGELOG section is the *entire* published body, GitHub's auto-generated notes (under squash-merge `stage → main` that is just the single batched merge PR) are **not** appended. The same notes are used for all five packages, because they ship as one synchronized release train sharing this changelog.

| Build | Notes shown |
|-------|-------------|
| **Prerelease** (nightly) | The current `## [Unreleased]` section, then the entries that wait in `changelog.d/`: the "what's cooking" view. |
| **Stable** (push to `main`) | The most recent *released* section, the first `## [` heading that is **not** `[Unreleased]`. |

GitHub takes at most 125,000 characters, so the step shortens notes over 124,000 bytes. An entry stays whole as long as it fits, the others show only their bold heading, and a line at the top links to the full `CHANGELOG.md` at the tag of the release.

This is why the changelog must be **cut at version-bump time** (step 2 of [How to release a new version](#how-to-release-a-new-version)):

- `scripts/release/cut-changelog.mjs` archives `[Unreleased]` into a dated, versioned section (labelled with the **server** version, e.g. `## [3.2.2] - 2026-06-10`) and opens a fresh, empty `[Unreleased]`.
- At release time the stable build emits that newly-cut section, so the notes are scoped to the release instead of re-emitting the entire growing `[Unreleased]` blob on every release.
- If a version bump forgets to cut, the release does **not** fail, it emits the previous released section and logs a `::warning::` that the top section does not mention `[<release-version>]`. **Re-running the workflow will NOT fix the already-published body**: once the tag exists, the tag-skip idempotency skips the "Create GitHub release" step (see [Idempotency](#idempotency)). To correct it, either edit the GitHub Release body by hand, or run the cut and then delete the stale tag **and** its GitHub Release before re-running (see ["A git tag exists but there is no GitHub Release"](#a-git-tag-exists-but-there-is-no-github-release)).

Between releases nobody edits `CHANGELOG.md`. A pull request that needs an entry adds it as a file in `changelog.d/`, and the **Changelog entry** check (`.github/workflows/changelog.yml`) is red without it. [changelog.d/README.md](changelog.d/README.md) says how to write one and which pull requests need none.

If the cut is made on `stage`, the files stay on `develop`, and prereleases built from it show their entries as not released yet. So once `CHANGELOG.md` has come back with the back-merge, run `collect-changelog.mjs` on `develop`, in a `release:` pull request of its own. It deletes those files without adding their entries twice, because it knows an entry by its exact text. Check two cases by hand:

- An entry that was reworded at the cut is added again: take it out of `[Unreleased]`.
- A new change that has the text of an older entry is not added. The script prints every entry it did not add: restore the file of such a change and reword it.

Keep `CHANGELOG.md` in [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) form (`### Added` / `### Changed` / `### Fixed` / etc. under `[Unreleased]`) so each cut section reads as clean release notes.

## Tags and GitHub Releases

### Tag naming convention

| Type | Pattern | Example |
|------|---------|---------|
| Server stable | `server-v{version}` | `server-v1.0.3` |
| TypeScript Client stable | `client-typescript-v{version}` | `client-typescript-v1.0.1` |
| Python Client stable | `client-python-v{version}` | `client-python-v1.0.1` |
| MCP Client stable | `client-mcp-v{version}` | `client-mcp-v0.1.0` |
| VS Code stable | `vscode-v{version}` | `vscode-v0.0.1` |
| Server prerelease | `server-v{version}-prerelease` | `server-v1.0.3-prerelease` |
| TypeScript Client prerelease | `client-typescript-v{version}-prerelease` | `client-typescript-v1.0.1-prerelease` |
| Python Client prerelease | `client-python-v{version}-prerelease` | `client-python-v1.0.1-prerelease` |
| MCP Client prerelease | `client-mcp-v{version}-prerelease` | `client-mcp-v0.1.0-prerelease` |
| VS Code prerelease | `vscode-v{version}-prerelease` | `vscode-v0.0.1-prerelease` |

### Tag lifecycle

1. A `-prerelease` tag is created (or force-updated) by the nightly workflow.
2. When the version is promoted to stable (merged to `main`), a stable tag (without `-prerelease`) is created.
3. The next nightly run cleans up all `-prerelease` tags and recreates them with the current versions.

## Registry Publishing

### npm (TypeScript Client)

- **Package name:** `rocketride`
- **Registry:** https://www.npmjs.com/package/rocketride
- **Authentication:** `NPM_TOKEN` secret
- **Skip logic:** Checks `npm view "rocketride@{version}" version` before publishing

### PyPI (Python Client)

- **Package name:** `rocketride`
- **Registry:** https://pypi.org/project/rocketride/
- **Authentication:** `PYPI_TOKEN` secret
- **Skip logic:** Checks `https://pypi.org/pypi/rocketride/{version}/json` HTTP status before publishing

### PyPI (MCP Client)

- **Package name:** `rocketride-mcp`
- **Registry:** https://pypi.org/project/rocketride-mcp/
- **Authentication:** `PYPI_TOKEN` secret
- **Skip logic:** Checks `https://pypi.org/pypi/rocketride-mcp/{version}/json` HTTP status before publishing

### VS Code Marketplace

- **Package name:** `rocketride`
- **Registry:** https://marketplace.visualstudio.com/
- **Authentication:** `VSCE_PAT` secret
- **Skip logic:** Catches "already exists" error from `vsce publish`

### Open VSX

- **Package name:** `rocketride`
- **Registry:** https://open-vsx.org/
- **Authentication:** `OVSX_PAT` secret
- **Skip logic:** Catches "already exists" error from `ovsx publish`

### MCP Registry

- **Listing:** `io.github.rocketride-org/rocketride` (defined in `server.json`)
- **Registry:** https://registry.modelcontextprotocol.io/
- **Workflow:** "Publish to MCP Registry" (`.github/workflows/publish-mcp-registry.yml`), started by hand on `main`. It is not part of `release.yaml`.
- **Authentication:** GitHub OIDC in the `release` environment; no secret is stored
- **Skip logic:** None. Registry versions are immutable, so a second run for the same version fails
- **Who controls the listing:** the registry grants publish rights on `io.github.rocketride-org/*` to any workflow with `id-token: write` in any repository of the organization, so write access to the organization's repositories is what controls the listing, not this workflow's `main` guard

## Build Matrix

Both workflows build on the same three platforms:

| Platform | Runner | Server artifact format |
|----------|--------|----------------------|
| Linux x64 | `ubuntu-22.04` | `.tar.gz` |
| Windows x64 | `windows-2022` | `.zip` |
| macOS ARM64 | `macos-14` | `.tar.gz` |

Client packages (TypeScript, Python, MCP) and the VS Code extension are platform-independent and are built only on the Ubuntu runner.

### Build dependencies

- **pnpm 10**: Package manager and workspace orchestration
- **vcpkg**: C++ dependency management with NuGet binary caching via GitHub Packages
- **CMake + Ninja**: C++ build system
- **Node.js 24**: TypeScript compilation and npm publishing
- **Python 3.12**: Python package building and PyPI publishing

## Troubleshooting

### A package was published to the registry but has no GitHub Release

This can happen if the workflow fails between the registry publish step and the GitHub Release creation step. To fix:

1. The git tag was not created, so re-running the workflow (push a new commit to `main` or re-run the failed workflow) will retry. The registry publish will be skipped (version already exists) and the GitHub Release will be created.

### A git tag exists but there is no GitHub Release

This means the tag was created manually or by a previous version of the workflow. To fix:

1. Delete the orphan tag:
   ```bash
   git push origin --delete {tag-name}
   git tag -d {tag-name}
   ```
2. Re-run the release workflow. It will recreate the tag and the GitHub Release.

### The nightly build is not running

- Check that the workflow is enabled in the GitHub Actions UI (Settings > Actions > General).
- The nightly always runs on schedule, there is no commit-based skip logic.
- You can manually trigger it via the GitHub Actions UI using "Run workflow".

### A stable release is being skipped

The release workflow skips a package if its git tag already exists. To check:

```bash
git tag -l '{package}-v{version}'
```

If the tag exists and you need to re-release, delete the tag first (see "A git tag exists but there is no GitHub Release" above).

### Registry credentials are expired

The following secrets must be configured in the `release` environment:

| Secret | Used for |
|--------|----------|
| `NPM_TOKEN` | Publishing to npm |
| `PYPI_TOKEN` | Publishing to PyPI |
| `VSCE_PAT` | Publishing to VS Code Marketplace |
| `OVSX_PAT` | Publishing to Open VSX |

Update these in GitHub Settings > Environments > `release` > Environment secrets.
