# Changelog entries

One file per pull request holds its entry for [`CHANGELOG.md`](../CHANGELOG.md). Do not edit `CHANGELOG.md` itself: when two pull requests add a line at the same place, the second one gets a merge conflict. Two files never conflict.

## Add an entry

Create `changelog.d/<issue number>-<a few words>.<section>.md`, in lower case, for example `3014-stop-crash.fixed.md`. Without an issue, take the number of the pull request.

```markdown
- **engine**: a task stopped during a scan no longer crashes.
```

Write what changes for the people who use the product. Start the entry with `- **scope**:` and indent every further line by two spaces. A file may hold several entries.

When the notes of a release are too long for GitHub, many entries show only their bold start. So `- **engine (a task stopped during a scan)**:` says more there than `- **engine**:`.

| Section      | For                                                                |
| ------------ | ------------------------------------------------------------------ |
| `breaking`   | a change that makes someone edit their code, pipelines or settings |
| `added`      | a new feature                                                      |
| `changed`    | a change to something that already worked                          |
| `deprecated` | something that still works and will be removed                     |
| `removed`    | something that is gone                                             |
| `fixed`      | a bug fix                                                          |
| `security`   | a fixed vulnerability                                              |

A pull request with changes for two sections adds two files.

## When an entry is needed

The **Changelog entry** check (`.github/workflows/changelog.yml`) reads the pull request title:

- `docs`, `test`, `ci`, `chore`, `build`, `revert` and `release` need no entry.
- Every other type (`feat`, `fix`, `perf`, `refactor`, `style`, ...), any type with `!`, and a title with no type need a file here.
- When a pull request that needs one changes nothing for users, a maintainer adds the `no-changelog` label.

An edit of `CHANGELOG.md` in a pull request that needs an entry is red, also beside a file here: the entry would come out twice. One opened before 2027-01-11 gets a warning instead, but an entry under a version that is already released is red there too.

## Move an entry out of CHANGELOG.md

For a pull request that was opened before this folder existed. The entry moves once, and later merges of `develop` no longer conflict on it:

1. Merge `develop` into your branch: `git fetch origin && git merge origin/develop` (in a fork, use the remote of this repository). A conflict in `CHANGELOG.md` is fine, the next step solves it.
2. Take the file of `develop` whole: `git checkout origin/develop -- CHANGELOG.md`.
3. Put your entry into a new file here, if it has none yet.
4. `git add CHANGELOG.md changelog.d`, commit and push.

Update such a branch with `git merge`, not `git rebase`: a rebase replays the old commits that edit `CHANGELOG.md`, and they conflict again.

## What happens to the files

The version-bump pull request runs `scripts/release/collect-changelog.mjs`, which moves every entry into `[Unreleased]` and deletes its file (see [RELEASE.md](../RELEASE.md)). The notes of a prerelease show the entries that wait here below those of `[Unreleased]`. To see what is not released yet, look here and under `[Unreleased]`.

After that, `git blame CHANGELOG.md` names the version bump. `git blame -C CHANGELOG.md` names the author of the entry, unless the entry is very short.
