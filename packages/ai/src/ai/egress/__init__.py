# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Credentials and the server-side services that use them.

- The keyring (:mod:`.keyring`, :mod:`.credentials_file`, :mod:`.origins`):
  the stored connections and their secrets.
- The credential types (:mod:`.credential_types`): the fields each type's
  connection holds and whether it holds scopes. What a connection's scopes
  admit is :mod:`ai.common.scopes`.
- A node's credential is read by the plain credential call
  (``self.server.credentials(type)``), which the server answers from the
  caller's keyring row.
- The egress service (:mod:`.service`, :mod:`.core`, :mod:`.identity`),
  with the login client's pieces they use (:mod:`.login`, :mod:`.trust`).
  It issues the engines' per-launch tokens and keeps the core the database
  doors' listener is to run on. The doors' code (:mod:`.doors`) is present,
  but the service opens no doors listener by default, so an engine's task
  file names no doors port and a door call is refused until the listener is
  wired.
"""
