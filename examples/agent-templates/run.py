"""Run one agent template: python run.py <template>.pipe "<message>"

Needs ROCKETRIDE_URI, ROCKETRIDE_APIKEY and ROCKETRIDE_ANTHROPIC_KEY in the
environment (or a .env file in the working directory).
"""

import asyncio
import sys

from rocketride import Question, RocketRideClient


async def main(pipe_file: str, message: str) -> None:
    async with RocketRideClient() as client:
        result = await client.use(filepath=pipe_file)
        token = result['token']
        try:
            question = Question()
            question.addQuestion(message)
            response = await client.chat(token=token, question=question)
            for answer in response.get('answers') or []:
                print(answer)
        finally:
            await client.terminate(token)


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit('usage: python run.py <template>.pipe "<message>"')
    asyncio.run(main(sys.argv[1], sys.argv[2]))
