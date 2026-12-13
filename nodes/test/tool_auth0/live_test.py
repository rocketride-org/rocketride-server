"""Run read-only synthetic checks against the local development engine.

Configure the FGA variables on the engine before running. The script deliberately
does not forward this process's environment or print credentials or task tokens.
"""

import asyncio
import json
import os
from pathlib import Path

CASES = (
    ('manager compensation', 'user:manager', 'document:compensation', True),
    ('intern compensation', 'user:intern', 'document:compensation', False),
    ('manager engineering', 'user:manager', 'document:engineering-handbook', True),
    ('intern engineering', 'user:intern', 'document:engineering-handbook', True),
    ('admin compensation', 'user:admin', 'document:compensation', False),
    ('intern employee handbook', 'user:intern', 'document:employee-handbook', True),
)


async def main():
    if os.environ.get('AUTH0_LIVE_TEST') != 'I_ACCEPT_LIVE_READS':
        print('Live checks disabled. Set AUTH0_LIVE_TEST=I_ACCEPT_LIVE_READS after authorization.')
        return 2
    uri, key = os.environ.get('AUTH0_TEST_ENGINE_URI'), os.environ.get('AUTH0_TEST_ENGINE_KEY')
    if not uri or not key:
        print('Set AUTH0_TEST_ENGINE_URI and AUTH0_TEST_ENGINE_KEY through an approved channel.')
        return 2
    from rocketride import RocketRideClient

    client = RocketRideClient(uri=uri, auth=key, env={}, request_timeout=20000)
    token = None
    failures = 0
    stage = 'connection'
    try:
        await client.connect(timeout=15000)
        pipeline = json.loads(Path(__file__).with_name('live-test.pipe').read_text(encoding='utf-8'))
        stage = 'validation'
        validation = await client.validate(pipeline)
        if validation.get('errors'):
            print('Pipeline validation failed.')
            return 1
        stage = 'startup'
        token = (await client.use(pipeline=pipeline, ttl=120))['token']
        for label, subject, resource, expected in CASES:
            stage = f'check: {label}'
            result = await client.tool(
                token=token,
                tool='fga_check',
                node_id='tool_auth0_fga_1',
                input={'subject': subject, 'relation': 'can_view', 'resource': resource},
                timeout=15000,
            )
            if (
                not isinstance(result, dict)
                or result.get('success') is not True
                or type(result.get('allowed')) is not bool
            ):
                print(f'{label}: check failed')
                failures += 1
                continue
            allowed = result['allowed']
            matches = allowed == expected
            print(f'{label}: {"allowed" if allowed else "denied"} ({"PASS" if matches else "FAIL"})')
            failures += not matches
        checks = [
            {'subject': subject, 'relation': 'can_view', 'resource': resource} for _, subject, resource, _ in CASES
        ]
        outcomes = []
        for native in (False, True):
            stage = 'native batch' if native else 'sequential batch'
            result = await client.tool(
                token=token,
                tool='fga_batch_check',
                node_id='tool_auth0_fga_1',
                input={'checks': checks, 'native': native},
                timeout=30000,
            )
            items = result.get('results') if isinstance(result, dict) and result.get('success') is True else None
            if (
                not isinstance(items, list)
                or len(items) != len(checks)
                or any(not isinstance(item, dict) or type(item.get('allowed')) is not bool for item in items)
            ):
                print(f'{stage}: failed')
                return 1
            outcomes.append([item['allowed'] for item in items])
        matches = outcomes[0] == outcomes[1] == [case[3] for case in CASES]
        print(f'Sequential/native comparison: {"PASS" if matches else "FAIL"}')
        failures += not matches
        return int(failures != 0)
    except Exception as exc:
        print(f'Pipeline execution failed during {stage} ({type(exc).__name__}).')
        return 1
    finally:
        if token:
            try:
                await client.terminate(token)
            except Exception:
                print('Could not terminate the test task; its idle TTL is 120 seconds.')
        await client.disconnect()


if __name__ == '__main__':
    if os.environ.get('AUTH0_LIVE_TEST') != 'I_ACCEPT_LIVE_READS':
        print('Live checks disabled. Set AUTH0_LIVE_TEST=I_ACCEPT_LIVE_READS after authorization.')
        raise SystemExit(2)
    raise SystemExit(asyncio.run(main()))
