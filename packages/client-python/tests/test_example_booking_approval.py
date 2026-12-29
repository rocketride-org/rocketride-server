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

"""The booking approval example, run as its guide says, against the answer entries a server writes.

``examples/agent-templates/booking_approval.py`` is run as ``python booking_approval.py <command> <arg>``
in an empty folder, with ``RocketRideClient`` replaced by a stand-in whose ``chat()`` returns the
entry the response node wrote for booking-approval.pipe on a live engine (a proposal, and a failed run).
"""

import json
import runpy
from pathlib import Path

import pytest

import rocketride

SCRIPT = Path(__file__).resolve().parents[3] / 'examples' / 'agent-templates' / 'booking_approval.py'
MESSAGE = 'QA Example, demo, Tue 10:00'
PROPOSAL = {'patient': 'QA Example', 'service': 'demo', 'slot': 'Tue 10:00', 'status': 'proposed'}


def entry(value):
    """The entry the response node writes for an agent's JSON answer."""
    return {
        'answer': [{'type': 'json', 'value': value}],
        'expectJson': True,
        'stopReason': 'end_turn',
        'tokens': {'cache_creation': 0, 'cache_read': 0, 'input': 10, 'model': 'claude-haiku-5-5', 'output': 10},
    }


FAILED = {
    'answer': [],
    'error': {
        'code': 'provider_error',
        'message': 'Planning the next step failed. The agent run failed.',
        'reason': None,
    },
    'expectJson': True,
    'tokens': None,
}


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Run the script with a command; the stand-in client answers with the entry given."""
    monkeypatch.chdir(tmp_path)

    def run(command, arg, answer=None):
        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def use(self, **kwargs):
                return {'token': kwargs['token']}

            async def chat(self, *, token, question):
                answers = answer if isinstance(answer, list) else [answer]
                return {'answers': answers, 'name': 'Question 1', 'result_types': {'answers': 'answers'}}

            async def terminate(self, token):
                pass

        monkeypatch.setattr(rocketride, 'RocketRideClient', Client)
        monkeypatch.setattr('sys.argv', [str(SCRIPT), command, arg])
        runpy.run_path(str(SCRIPT), run_name='__main__')
        return capsys.readouterr().out.splitlines()

    return run


def saved_id(out):
    """The request id a `request` run printed."""
    assert out[-1].startswith('Saved for approval: '), out
    return out[-1].split()[3].rstrip('.')


def pending(tmp_path):
    return sorted(p.name for p in (tmp_path / 'pending').glob('*')) if (tmp_path / 'pending').exists() else []


def bookings(tmp_path):
    path = tmp_path / 'bookings.jsonl'
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_request_saves_a_valid_proposal_for_approval(run, tmp_path):
    out = run('request', MESSAGE, entry(PROPOSAL))

    assert json.loads(out[0]) == PROPOSAL
    request_id = saved_id(out)
    assert pending(tmp_path) == [f'{request_id}.json']
    assert json.loads((tmp_path / 'pending' / f'{request_id}.json').read_text()) == {
        'message': MESSAGE,
        'proposal': PROPOSAL,
    }
    assert bookings(tmp_path) == []


def test_approve_books_once_and_a_second_approve_is_refused(run, tmp_path):
    request_id = saved_id(run('request', MESSAGE, entry(PROPOSAL)))

    assert run('approve', request_id)[0].startswith(f'Booked {request_id}:')
    with pytest.raises(SystemExit) as refused:
        run('approve', request_id)

    assert refused.value.code == f'No saved request {request_id} in pending/'
    assert bookings(tmp_path) == [{**PROPOSAL, 'id': request_id, 'status': 'booked'}]
    assert pending(tmp_path) == []


def test_a_rejected_request_cannot_be_approved(run, tmp_path):
    request_id = saved_id(run('request', MESSAGE, entry(PROPOSAL)))

    assert run('reject', request_id) == [f'Rejected {request_id}. Nothing was booked.']
    with pytest.raises(SystemExit):
        run('approve', request_id)

    assert bookings(tmp_path) == []


def test_a_booked_slot_is_refused_and_the_request_stays_pending(run, tmp_path):
    first = saved_id(run('request', MESSAGE, entry(PROPOSAL)))
    second = saved_id(run('request', MESSAGE, entry(PROPOSAL)))
    run('approve', first)

    assert run('approve', second) == ['The slot Tue 10:00 is not offered or is already booked. Not booked.']
    assert pending(tmp_path) == [f'{second}.json']
    assert len(bookings(tmp_path)) == 1


@pytest.mark.parametrize(
    'reply',
    [
        {'status': 'unavailable', 'slot': 'Fri 09:00', 'free_slots': ['Mon 09:00', 'Tue 10:00']},
        {'status': 'missing', 'missing': ['patient']},
        {**PROPOSAL, 'slot': 'Fri 09:00'},
        {**PROPOSAL, 'patient': ' '},
    ],
    ids=['unavailable', 'missing', 'slot-not-offered', 'blank-patient'],
)
def test_an_answer_that_cannot_be_booked_saves_nothing(run, tmp_path, reply):
    out = run('request', MESSAGE, entry(reply))

    assert out == [json.dumps(reply), 'Nothing to approve.']
    assert pending(tmp_path) == []


def test_the_last_answer_entry_is_read(run, tmp_path):
    unavailable = {'status': 'unavailable', 'slot': 'Fri 09:00', 'free_slots': ['Tue 10:00']}
    out = run('request', MESSAGE, [entry(unavailable), entry(PROPOSAL)])

    assert json.loads(out[0]) == PROPOSAL
    assert pending(tmp_path) == [f'{saved_id(out)}.json']


def test_a_failed_run_stops_with_the_agent_error(run, tmp_path):
    with pytest.raises(SystemExit) as failed:
        run('request', MESSAGE, FAILED)

    assert failed.value.code == 'The agent failed: Planning the next step failed. The agent run failed.'
    assert pending(tmp_path) == []
