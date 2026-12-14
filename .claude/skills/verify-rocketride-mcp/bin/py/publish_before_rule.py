"""Make a pipe live the way the pipe door did before the README rule (piece 4f), for p12's "live pipes stay live".

Usage: engine publish_before_rule.py <spec.json>
The spec names orgId, userId, registryName, pipeline, audience and billingTeam. It writes what
`rrext_deploy add` with a deployTo wrote for a pipeline dict before the rule: the version with the default
store block and its manifest, then the audience's pointer, through the account calls the door makes.
Prints {"version": N}.
"""

import asyncio
import json
import os
import sys

sys.path.insert(0, os.environ['RRV_SAAS_SRC'])
if '--saas' not in sys.argv:
    sys.argv.append('--saas')

import ai.account  # noqa: E402,F401  selects the SaaS account
from ai.account import account  # noqa: E402
from ai.account.pipe_bundle import default_store_block, pipe_manifest  # noqa: E402
from extension.saas.db.session import init_engine  # noqa: E402


async def main(spec: dict) -> dict:
    init_engine(os.environ['RR_DB_URL'])
    pipeline = {**spec['pipeline'], 'store': default_store_block()}
    actor = {'userId': spec['userId'], 'display': 'rrv', 'email': ''}
    entry = await account.deployments_publish(
        spec['orgId'],
        spec['registryName'],
        pipeline,
        actor,
        comment='rrv: live before the README rule',
        metadata={'manifest': pipe_manifest(pipeline, pipeline['store'])},
    )
    await account.deployments_deploy(
        spec['orgId'], spec['audience'], spec['registryName'], entry['version'], actor, spec['billingTeam']
    )
    return {'version': entry['version']}


if __name__ == '__main__':
    with open(sys.argv[1]) as f:
        print(json.dumps(asyncio.run(main(json.load(f)))))
