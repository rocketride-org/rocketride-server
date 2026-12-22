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
"""Run one agent template: python run.py <template>.pipe "<message>"

Needs ROCKETRIDE_URI and ROCKETRIDE_APIKEY in the environment (or a .env file
in the working directory), and an Anthropic connection in Settings > Agent
Connections chosen for the template's llm_anthropic node.
"""

import asyncio
import sys

from rocketride import Answer, Question, RocketRideClient


async def main(pipe_file: str, message: str) -> None:
    async with RocketRideClient() as client:
        result = await client.use(filepath=pipe_file)
        token = result['token']
        try:
            question = Question()
            question.addQuestion(message)
            response = await client.chat(token=token, question=question)
            if not response.get('answers'):
                sys.exit('The run gave no answer.')
            answer = Answer.fromResult(response)
            if answer.error:
                sys.exit(f'The run failed: {answer.error.message}')
            print(answer.getText())
        finally:
            await client.terminate(token)


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit('usage: python run.py <template>.pipe "<message>"')
    asyncio.run(main(sys.argv[1], sys.argv[2]))
