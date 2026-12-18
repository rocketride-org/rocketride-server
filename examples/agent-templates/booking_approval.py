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
or days later, from another process. It resumes from the saved file, runs the
pipeline again to check the slot is still in the offered list, and only then
writes the booking to bookings.jsonl. It does not check earlier bookings:
replace that file with your calendar, which should refuse a double booking. The pipeline never books: the approval and the write
are in this script, and only this script talks to the pipeline.

Needs ROCKETRIDE_URI and ROCKETRIDE_APIKEY in the environment (or a .env file
in the working directory), and an Anthropic connection in Settings > Agent
Connections chosen for the pipeline's llm_1 node.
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
    """
    async with RocketRideClient() as client:
        task = await client.use(filepath=str(PIPE))
        try:
            question = Question(expectJson=True)
            question.addQuestion(message)
            result = await client.chat(token=task['token'], question=question)
        finally:
            await client.terminate(task['token'])
    answer = Answer(expectJson=True)
    answer.setAnswer(result['answers'][0])
    return answer.getJson()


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
    if proposal.get('status') != 'proposed':
        print('Nothing to approve.')
        return
    request_id = uuid.uuid4().hex[:8]
    PENDING.mkdir(exist_ok=True)
    (PENDING / f'{request_id}.json').write_text(json.dumps({'message': message, 'proposal': proposal}))
    print(f'Saved for approval: {request_id}. Run: python booking_approval.py approve {request_id}')


def approve(request_id: str) -> None:
    """
    Resume a saved request: check the slot is still offered, then book it.

    Args:
        request_id: The id `request` printed.
    """
    saved_file = saved_request(request_id)
    saved = json.loads(saved_file.read_text())
    recheck = asyncio.run(check(saved['message']))
    if recheck.get('status') != 'proposed' or recheck.get('slot') != saved['proposal'].get('slot'):
        print('The slot is no longer free. Not booked:', json.dumps(recheck))
        return
    booking = {**saved['proposal'], 'id': request_id, 'status': 'booked'}
    with BOOKINGS.open('a') as bookings:
        bookings.write(json.dumps(booking) + '\n')
    saved_file.unlink()
    print(f'Booked {request_id}:', json.dumps(booking))


def reject(request_id: str) -> None:
    """
    Delete a saved request without booking it.

    Args:
        request_id: The id `request` printed.
    """
    saved_request(request_id).unlink()
    print(f'Rejected {request_id}. Nothing was booked.')


if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] not in ('request', 'approve', 'reject'):
        sys.exit('usage: python booking_approval.py request "<message>" | approve <id> | reject <id>')
    {'request': request, 'approve': approve, 'reject': reject}[sys.argv[1]](sys.argv[2])
