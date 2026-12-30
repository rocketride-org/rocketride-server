- **builder (shell package in the release archive)**: the release archive, and the Docker image made from it, include
  the shell package, so `/client/shell` answers and `rocketride init` finishes against them. A build that would pack
  an archive without it stops with an error instead.
- **client-python (`init --json`)**: a download that fails is named in the result, under `downloads.failed` with its
  reason, for example `shell.tgz` and `HTTP 404`.
