- **deploy**: A slow deploy no longer undoes a rollback made while it was reading its version.
  A rollback to the version a place already served, made within one step of the clock after the
  earlier deploy (about 16 ms on Windows; up to a second with a database that stores whole seconds),
  read as no change, so a deploy that was still waiting for its artifact went through and replaced it.
  The check now compares the position of the last move in the history, which two moves never share.
