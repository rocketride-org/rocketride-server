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
The doors: a node's database, vector and graph doors, run by the server.

An engine's nodes send door operations to the server over the engine's data
channel, as plain channel commands (``door.open``, ``db.read``, ``vec.search``,
``graph.query`` ..., registered in :mod:`.channel` beside ``state.*`` and ``fs_*``); the
server holds the connection to the database, the credential and the
transaction. The package:

- :mod:`.service`: the doors service, its handles, and the calls the server
  makes when a binding or an engine ends;
- :mod:`.targets`: which physical database a resolved scope reaches (§7.3);
- :mod:`.backend`: what the service and its three backends (:mod:`.database`,
  :mod:`.vector`, :mod:`.graph`) share.

A request is a door command and its arguments (``door.open``, ``db.read``
...), with a binary payload when it carries one; its reply is the command's
body, or ``{error: {class, kind?, message}}``. One request and one reply
hold at most ``backend.MAX_REQUEST_BYTES`` and ``backend.MAX_REPLY_BYTES``.
"""

from __future__ import annotations
