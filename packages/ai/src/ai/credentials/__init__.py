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
The server's credentials: the stored connections, their types, and the checks made on them.

- The keyring (:mod:`.keyring`, :mod:`.credentials_file`, :mod:`.origins`):
  the stored connections and their secrets. On OSS the keyring is a file the
  server owns; the SaaS extension registers its database backend in its place.
- The credential types (:mod:`.credential_types`): the fields each type's
  connection holds and whether it holds scopes. What a connection's scopes
  admit is :mod:`ai.common.scopes`.
- A database-login connection's checks (:mod:`.login`): its client
  certificate, its options, its sslmode and its login tiers.
- What a connection to a customer's server trusts over TLS (:mod:`.trust`):
  the system's roots and the operator's CA file (``RR_OUTBOUND_CA_FILE``).

A node's credential is read by the plain credential call
(``self.server.credentials(type)``), which the server answers from the
caller's keyring row over the engine's data channel. A node's database,
vector and graph doors are :mod:`ai.doors`.
"""
