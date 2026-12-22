# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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
Google Sheets tool node global state backed by the shared Workspace lifecycle.

Two services share this package: Google Sheets signs in with its Google
connection, and Google Sheets (app), the ``tool_sheets_app`` provider, acts
through its Google Cloud connection, as every Google Workspace service's
(app) service does (:class:`~..IGlobal.GoogleToolGlobalBase`).
"""

from __future__ import annotations

from ..IGlobal import GoogleToolGlobalBase
from .client import SERVICE


class IGlobal(GoogleToolGlobalBase):
    """Global state for Google Sheets: resolved access plus a Sheets v4 service per tier."""

    SERVICE = SERVICE
    SPEC_NAME = 'SHEETS'
