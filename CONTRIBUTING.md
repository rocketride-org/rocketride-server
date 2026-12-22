# Contributing to RocketRide Engine

Thank you for your interest in contributing to RocketRide Engine! This document provides guidelines and instructions for contributing.

## Code of Conduct

By participating in this project, you agree to abide by our Code of Conduct. Please be respectful and considerate in all interactions.

## Getting Started

1. **Fork the repository** on GitHub
2. **Clone your fork** locally:
   ```bash
   git clone https://github.com/rocketride-org/rocketride-server.git
   cd rocketride-server
   ```
3. **Set up your development environment** following the [Development Setup Guide](docs/development/index.md)

## Development Workflow

### Branching Strategy

- `main`: Stable release branch
- `develop`: Integration branch (target all PRs here)
- `release/*`: Release preparation branches

All other branches **must** follow the naming convention:

```text
<type>/RR-<issue-number>-<short-description>
```

| Type        | Use                     |
| ----------- | ----------------------- |
| `feat/`     | New functionality       |
| `fix/`      | Bug fix                 |
| `hotfix/`   | Critical production fix |
| `docs/`     | Documentation only      |
| `refactor/` | Code cleanup            |
| `chore/`    | Tooling, deps, build    |

**Examples:**

- `fix/RR-123-sql-injection-prevention`
- `feat/RR-456-add-nomic-embeddings`
- `chore/RR-789-pin-release-deps`

> A GitHub Ruleset enforces this convention, pushes with non-conforming branch names will be rejected.

### Making Changes

1. **Open or find an issue**: every PR must be linked to an issue
2. Create a branch from the issue:

   ```bash
   # Preferred: use GitHub CLI (auto-links the branch to the issue)
   gh issue develop 123 --name "fix/RR-123-short-description" --checkout

   # Or manually:
   git checkout develop
   git pull origin develop
   git checkout -b fix/RR-123-short-description
   ```

3. Make your changes, ensuring:

   - Code follows the project style guidelines
   - All tests pass
   - New code has appropriate tests
   - Documentation is updated as needed

4. Commit your changes with clear, descriptive messages:
   ```bash
   git add .
   git commit -m "feat: add new feature description"
   ```

### Commit Message Format

We follow [Conventional Commits](https://www.conventionalcommits.org/):

- `feat:` - New feature
- `fix:` - Bug fix
- `docs:` - Documentation changes
- `style:` - Code style changes (formatting, etc.)
- `refactor:` - Code refactoring
- `test:` - Test additions or modifications
- `chore:` - Build process or auxiliary tool changes

### Pull Request Process

1. Push your branch to GitHub:

   ```bash
   git push origin fix/RR-123-short-description
   ```

2. Open a Pull Request against the `develop` branch

3. **Link the issue**: use `Fixes #123`, `Closes #123`, or `Resolves #123` in the PR description (required by CI)

4. Fill out the PR template with:

   - Description of changes
   - Linked issue number
   - Testing performed
   - Breaking changes (if any)

5. **Wait for the quick checks** before requesting a review. A push to a pull request into `develop` runs lint, a secret scan and the shell API contract check, and reports in a few minutes. It does not build or run the test suites: the merge queue does that (step 7), so run `./builder test` locally first.

   PRs with failing checks will not be reviewed until the checks are green.

   If the run was cancelled with a comment that your branch is behind `develop`, bring `develop` into it and push:

   ```bash
   git fetch origin
   git rebase origin/develop
   ```

   To build and test on the pull request itself, on every platform, a maintainer can add the `ci:full` label; the build runs on the next push.

6. Wait for code review and address feedback. Every review conversation must be resolved before the pull request can merge.

7. **Merge through the merge queue.** Once the pull request is approved, someone with write access clicks **Merge when ready**. The queue builds the pull request on top of the current `develop` (and the pull requests queued ahead of it), runs every test suite on Linux, Windows and macOS, and merges it when they pass. This takes about an hour.

   - If the queue's run fails, the pull request is removed from the queue and stays open. Fix it, push, get it approved again and queue it again.
   - After queueing, look at the [merge queue](https://github.com/rocketride-org/rocketride-server/queue/develop). A pull request marked **Merge conflicts** there will not build: remove it from the queue, bring `develop` into the branch, resolve the conflict and queue it again. The pull request's own page does not show this.
   - Do not queue two pull requests that edit the same files at the same time. Queue one, wait for it to merge, update the other from `develop`, then queue it.

   If the queue's build fails on code you did not touch, and it compiles cleanly on your machine after a rebase, you've found a bug in CI or the build itself. Please open an issue and feel free to follow up with a PR to fix it.

## Code Style Guidelines

### C++ (Core and Engine Libraries)

- Use C++17 features
- Follow the existing code style
- Use meaningful variable and function names
- Add comments for complex logic
- Include MIT license header in new files

### Python (Nodes, AI, Clients)

- Follow PEP 8 style guidelines
- Use type hints where appropriate
- Use single quotes for strings (as configured in ruff)
- Add docstrings to all public functions and classes
- Include MIT license header in new files

### TypeScript (Clients, UI)

- Follow ESLint configuration
- Use TypeScript strict mode
- Prefer interfaces over type aliases for objects
- Add JSDoc comments to public APIs
- Include MIT license header in new files

## Testing

### Running Tests

```bash
# All tests
./builder test

# C++ engine tests only
./builder server:test

# Python tests only (nodes, AI, clients)
./builder nodes:test
./builder ai:test
./builder client-python:test

# TypeScript tests only
./builder client-typescript:test
```

### Writing Tests

- Write unit tests for new functionality
- Ensure edge cases are covered
- Use descriptive test names
- Mock external dependencies appropriately

## Documentation

- Update README files when adding new features
- Add inline comments for complex code
- Update API documentation for public interfaces
- Include examples for new functionality

## Apps for the Store Use Catalog Nodes Only

Pipelines bundled in an app published to the RocketRide store may use only
catalog nodes: the nodes that ship with the engine, kept under
`nodes/src/nodes/` in this repository and listed in the node catalog on the
docs site. A custom node (published to one server with
`rocketride deploy add <node>.rrnode --kind node --deploy-to @me`, or read
from the node sources a server is started with, `--nodes=<folder>`) loads
only on that server. A node folder written by hand into the engine's own
`nodes/` directory is not a way to add a node: nothing lists it, and the
one case it is read is a task on the engine's host that is served a node of
the same name, which then runs that folder in place of the served version.
Do not leave one there. RocketRide Cloud loads none and also refuses the few
catalog nodes marked `nosaas`, so
being in the catalog is necessary, not sufficient. Store reviewers reject a
submission whose pipelines reference a node outside the catalog, and nothing
before review checks this: the Package and Store preflights do not read
`.pipe` providers, and a workspace's `.rocketride/services-catalog.json`
mirrors whichever engine it last synced from, local nodes included.

If the catalog has no node for a step, first ask whether it is app logic
(the app sends documents, drives pipes and decides what runs next) or
bounded Python an agent can run through `tool_python` (sandboxed:
allowlisted imports only, no network, filesystem or subprocess access). Only
a step that must run inside the engine is a candidate for a catalog node:
open an issue, then follow
[Prototyping Local Nodes](docs/development/nodes/index.md#prototyping-local-nodes)
to a pull request. Settle this before building; reviewers check it.

## Reporting Issues

When reporting issues, please include:

1. Clear, descriptive title
2. Steps to reproduce
3. Expected behavior
4. Actual behavior
5. Environment details (OS, versions, etc.)
6. Relevant logs or error messages

## Feature Requests

Feature requests are welcome! Please:

1. Check existing issues for duplicates
2. Describe the use case
3. Explain the expected behavior
4. Consider implementation implications

## Questions?

If you have questions, feel free to:

- Open a GitHub Discussion
- Check existing documentation
- Review closed issues for similar questions

Thank you for contributing to RocketRide Engine!
