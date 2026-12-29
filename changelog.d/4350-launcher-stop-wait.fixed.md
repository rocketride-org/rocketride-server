- **server (a stop no longer waits on a helper `docker` or `kubectl` left behind)**: stopping a task, or rolling
  back a start that failed, no longer hangs while a process the `docker` or `kubectl` command started still holds
  that command's output open.
