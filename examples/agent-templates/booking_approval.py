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
"""Booking with approval between runs: the agent proposes, a person approves later, the script books.

    python booking_approval.py request "Book Ana Silva for a check-up on Tue 10:00"
    python booking_approval.py approve <request-id>
    python booking_approval.py reject <request-id>

`request` runs booking-approval.pipe once and saves the proposal under
pending/<request-id>.json, then exits: nothing waits. `approve` can run minutes
or days later, from another process. It resumes from the saved file, checks
the slot is in the offered list and has no booking in bookings.jsonl yet, and
only then writes the booking. A slot already booked is refused. The check and
the write are not locked, so two approvals run at the same moment can both book
the same slot. Replace that file with your calendar, which should refuse a
double booking the same way. The
pipeline never books: the approval and the write are in this script, and only
this script talks to the pipeline.

Needs ROCKETRIDE_URI and ROCKETRIDE_APIKEY in the environment (or a .env file
in the working directory), and an Anthropic connection called Anthropic in
Settings > Agent Connections (yours, your home team's or your workspace's): the
pipeline's llm_1 node names it.
"""

import asyncio
import json
import sys
import uuid
from pathlib import Path

from rocketride import Answer, Question, RocketRideClient

PIPE = Path(__file__).with_name('booking-approval.pipe')
PENDING = Path('pending')
BOOKINGS = Path('bookings.jsonl')


async def check(message: str) -> dict:
    """
    Run the pipeline once and return the agent's JSON reply.

    Args:
        message: The text sent to the pipeline's chat source.

    Returns:
        The agent's reply, parsed as JSON.

    Raises:
        SystemExit: When the run failed, or the agent's reply was not JSON.
    """
    async with RocketRideClient() as client:
        task = await client.use(filepath=str(PIPE), token=f'booking-approval-{uuid.uuid4().hex[:8]}')
        try:
            question = Question(expectJson=True)
            question.addQuestion(message)
            result = await client.chat(token=task['token'], question=question)
        finally:
            await client.terminate(task['token'])
    answer = Answer.fromResult(result)
    if answer.error:
        sys.exit(f'The agent failed: {answer.error.message}')
    return answer.getJson()


REQUIRED = ('patient', 'service', 'slot')
# The slots booking-approval.pipe offers. The script checks a proposed slot itself: the
# agent's reply is not proof. Keep this list and the pipe's instructions in step.
OFFERED = ('Mon 09:00', 'Mon 14:00', 'Tue 10:00', 'Wed 16:00')


def complete(proposal: object) -> bool:
    """
    Tell whether a proposal can be booked.

    Args:
        proposal: The agent's answer.

    Returns:
        True for status proposed with a non-empty patient and service and a slot in OFFERED.
    """
    return (
        isinstance(proposal, dict)
        and proposal.get('status') == 'proposed'
        and all(isinstance(proposal.get(key), str) and proposal[key].strip() for key in REQUIRED)
        and proposal['slot'].strip() in OFFERED
    )


def booked_slots() -> set:
    """
    Read the slots that bookings.jsonl already holds.

    Returns:
        The set of booked slots, empty when the file does not exist.
    """
    if not BOOKINGS.exists():
        return set()
    return {json.loads(line)['slot'] for line in BOOKINGS.read_text().splitlines() if line.strip()}


def saved_request(request_id: str) -> Path:
    """
    Return the file of a saved request.

    Args:
        request_id: The id `request` printed.

    Returns:
        The path of pending/<request-id>.json.

    Raises:
        SystemExit: When no request with that id is saved.
    """
    saved_file = PENDING / f'{request_id}.json'
    if not saved_file.exists():
        sys.exit(f'No saved request {request_id} in {PENDING}/')
    return saved_file


def request(message: str) -> None:
    """
    Check a booking request and save the agent's proposal for approval.

    Args:
        message: The booking request in plain words.
    """
    proposal = asyncio.run(check(message))
    print(json.dumps(proposal))
    if not complete(proposal):
        print('Nothing to approve.')
        return
    request_id = uuid.uuid4().hex[:8]
    PENDING.mkdir(exist_ok=True)
    (PENDING / f'{request_id}.json').write_text(json.dumps({'message': message, 'proposal': proposal}))
    print(f'Saved for approval: {request_id}. Run: python booking_approval.py approve {request_id}')


def approve(request_id: str) -> None:
    """
    Resume a saved request: check the slot is offered and not yet booked, then book it.

    Args:
        request_id: The id `request` printed.
    """
    saved_file = saved_request(request_id)
    claimed = saved_file.with_suffix('.approving')
    try:
        saved_file.rename(claimed)  # atomic: a concurrent approve or reject now finds nothing
    except FileNotFoundError:
        sys.exit(f'Request {request_id} was already approved or rejected')
    saved = json.loads(claimed.read_text())
    slot = saved['proposal']['slot'].strip()
    if not complete(saved['proposal']) or slot in booked_slots():
        claimed.rename(saved_file)  # keep it retryable
        print(f'The slot {slot} is not offered or is already booked. Not booked.')
        return
    booking = {**saved['proposal'], 'slot': slot, 'id': request_id, 'status': 'booked'}
    try:
        bookings = BOOKINGS.open('a')
    except BaseException:
        claimed.rename(saved_file)  # nothing was written: keep it retryable
        raise
    with bookings:
        bookings.write(json.dumps(booking) + '\n')
    claimed.unlink()
    print(f'Booked {request_id}:', json.dumps(booking))


def reject(request_id: str) -> None:
    """
    Delete a saved request without booking it.

    Args:
        request_id: The id `request` printed.
    """
    try:
        saved_request(request_id).unlink()
    except FileNotFoundError:
        sys.exit(f'Request {request_id} is being approved or was already handled')
    print(f'Rejected {request_id}. Nothing was booked.')


if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] not in ('request', 'approve', 'reject'):
        sys.exit('usage: python booking_approval.py request "<message>" | approve <id> | reject <id>')
    {'request': request, 'approve': approve, 'reject': reject}[sys.argv[1]](sys.argv[2])
