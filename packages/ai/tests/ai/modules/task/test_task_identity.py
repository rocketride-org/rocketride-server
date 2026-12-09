# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""Owner-scoped task identity: the owner derivation and the monitor key.

A task is uniquely ``{owner}.{projectId}.{source}`` — the owner of a dev
run is its user, the owner of a deploy run is its team. These tests pin
``TaskControl.owner_id`` and the monitor key grammar (``owner_key``).

Resolution itself (team scope, the caller's own dev run, owner-match access)
is ``TaskServer.resolve_target``'s and is pinned by the security matrix.
"""

from __future__ import annotations

from ai.modules.task.address import build_address
from ai.modules.task.task_control import TaskControl
from ai.modules.task.commands.cmd_monitor import owner_key


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _control(*, run_kind='dev', user_id='user-1', team_id='team-1', project_id='proj-1', source='src-1'):
    """Build a real TaskControl carrying the owner model."""
    control = TaskControl()
    control.run_kind = run_kind
    control.userId = user_id
    control.teamId = team_id
    control.project_id = project_id
    control.source = source
    control.developer_id = 'acme'
    control.address = build_address('acme', project_id, source)
    control.id = control.address
    return control


# ---------------------------------------------------------------------------
# TaskControl.owner_id — the single owner derivation
# ---------------------------------------------------------------------------


def test_owner_id_is_user_for_dev_and_team_for_deploy():
    """Monitor keys and lookups scope by this owner, never by attribution."""
    assert _control(run_kind='dev').owner_id == 'user-1'
    assert _control(run_kind='deploy').owner_id == 'team-1'


def test_owner_kind_overrides_the_run_kind_default():
    """owner_kind is the authority when stamped: a user-owned deploy (@me)
    resolves to its USER even though run_kind is 'deploy' — the billing
    teamId never becomes the visibility owner of a personal run.
    """
    me_deploy = _control(run_kind='deploy')
    me_deploy.owner_kind = 'user'
    assert me_deploy.owner_id == 'user-1'


def test_owner_key_grammar():
    """The monitor key is p.{runKind}.{owner}.{project}.{source} — the runKind
    segment separates a user's dev run from that SAME user's @me deploy of the
    same pipeline (both user-owned, so owner alone would alias them).
    """
    assert owner_key('dev', 'user-1', 'proj-1', 'src-1') == 'p.dev.user-1.proj-1.src-1'
    assert owner_key('deploy', 'team-1', 'proj-1', 'src-1') == 'p.deploy.team-1.proj-1.src-1'
    # The @me case: same owner as dev, distinct key via the segment.
    assert owner_key('deploy', 'user-1', 'proj-1', 'src-1') == 'p.deploy.user-1.proj-1.src-1'
    assert owner_key('deploy', 'user-1', 'proj-1', 'src-1') != owner_key('dev', 'user-1', 'proj-1', 'src-1')
