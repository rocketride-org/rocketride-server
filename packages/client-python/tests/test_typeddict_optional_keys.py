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

"""
A TypedDict member marked NotRequired is an optional key on every Python the client supports.

Guards Python 3.10, the client's declared minimum: there, typing's TypedDict takes typing_extensions'
NotRequired as a required key, so ``__optional_keys__`` came back empty. These pass on 3.11 and later
either way. One type per module that marks members NotRequired; credentials' own is in
test_credentials.py.
"""

from rocketride.types.account import InviteMemberParams
from rocketride.types.billing import PlanAction
from rocketride.types.events import TASK_EVENT_END
from rocketride.types.log import LogStreamEntry
from rocketride.types.pipeline import SUBMIT_RESULT


def test_an_invites_team_assignments_and_dev_team_are_optional():
    """account: InviteMemberParams."""
    assert InviteMemberParams.__optional_keys__ == {'teamAssignments', 'devTeamId'}
    assert InviteMemberParams.__required_keys__ == {'email', 'givenName', 'familyName', 'role'}


def test_a_plan_actions_subject_is_optional():
    """billing: PlanAction."""
    assert PlanAction.__optional_keys__ == {'subject'}
    assert PlanAction.__required_keys__ == {'type', 'url', 'label'}


def test_a_task_ends_reason_and_control_are_optional():
    """events: TASK_EVENT_END (test_restart.py also reads its ``reason``)."""
    assert TASK_EVENT_END.__optional_keys__ == {'reason', 'controlId'}
    assert TASK_EVENT_END.__required_keys__ == {'action', 'name', 'projectId', 'source'}


def test_a_log_stream_entrys_version_is_optional_beside_its_total_false_base():
    """log: LogStreamEntry, whose base LogChaptersResult is total=False (every member of it optional)."""
    assert LogStreamEntry.__optional_keys__ == {
        'chapters',
        'segments',
        'startTime',
        'endTime',
        'horizonSeq',
        'completed',
        'version',
    }
    assert LogStreamEntry.__required_keys__ == {'teamId', 'teamName', 'runKind', 'ownerKind', 'owner'}


def test_a_submit_results_connections_are_optional():
    """pipeline: SUBMIT_RESULT (total=False): ``credentials`` is absent for a run with no credentialed node."""
    assert 'credentials' in SUBMIT_RESULT.__optional_keys__
    assert SUBMIT_RESULT.__required_keys__ == frozenset()
