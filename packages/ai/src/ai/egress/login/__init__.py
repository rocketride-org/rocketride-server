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
The login lane for customer databases (egress proxy plan, E6; panda R75).

A database node keeps its own driver and connects to a proxy listener that
speaks the database's wire protocol. It logs in as ``<type>/<label>``, with
the engine's per-launch token as the password under spawn. The proxy proves
the engine from that login, resolves the label to the keyring connection,
logs in UPSTREAM with the connection's own user and password, and relays the
bytes. So no password a node holds reaches its database, and the driver keeps
COPY, LISTEN/NOTIFY, cursors and prepared statements.

- :mod:`.lane`: what every protocol shares: the login's refusals, the upstream
  it names, its TLS policy, and the open sessions a revocation closes.
- :mod:`.postgres`: the Postgres terminator.
- :mod:`.mysql`: the MySQL terminator, which also serves MariaDB.
"""
