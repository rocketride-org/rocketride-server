"""Create the rights fixture in a fresh SaaS database: users, their orgs and teams, keys.

Usage: engine saas_users.py <spec.json> <fixtures.json>

The orgs, roles, teams, permissions and credits come from the .bootstrap manifest named by
RR_BOOTSTRAP_FILE, applied by provision_new_user exactly as a first sign-in applies it.
Developer ids and scoped keys are then written through the same service calls the
engine's handlers use. Prints nothing secret; the keys go only to <fixtures.json>.
"""

import asyncio
import json
import os
import sys

sys.path.insert(0, os.environ['RRV_SAAS_SRC'])
if '--saas' not in sys.argv:
    sys.argv.append('--saas')

import ai.account  # noqa: E402,F401  breaks the circular import, as appseed.py does
from sqlalchemy import select  # noqa: E402

from extension.saas.account_service import AccountService  # noqa: E402
from extension.saas.bootstrap import load_bootstrap_manifest  # noqa: E402
from extension.saas.db.models import Organization, Team  # noqa: E402
from extension.saas.db.session import get_session, init_engine  # noqa: E402
from extension.saas.marketplace.apps import set_developer  # noqa: E402


async def build(spec: dict) -> dict:
    init_engine(os.environ['RR_DB_URL'])
    load_bootstrap_manifest()
    service = AccountService()

    users = {}
    for u in spec['users']:
        user, _ = await service.upsert_user(
            zitadel_id=f'rrv-{u["id"]}', display_name=u['name'], email=u['email'], email_verified=True
        )
        key = await service.provision_new_user(user.id, u['name'])
        users[u['id']] = {'userId': user.id, 'email': u['email'], 'key': key}

    async with get_session() as session:
        orgs = {o.name: o.id for o in (await session.execute(select(Organization))).scalars()}
        teams = {}
        for t in (await session.execute(select(Team))).scalars():
            teams[f'{t.org_id}/{t.name}'] = t.id

    out_orgs = {}
    for o in spec['orgs']:
        org_id = orgs[o['name']]
        await set_developer(org_id, o['developerId'])
        out_orgs[o['id']] = {
            'orgId': org_id,
            'name': o['name'],
            'developerId': o['developerId'],
            'teams': {t['id']: {'teamId': teams[f'{org_id}/{t["name"]}'], 'name': t['name']} for t in o['teams']},
        }

    keys = {}
    for k in spec.get('scopedKeys', []):
        org = out_orgs[k['org']]
        info, full_key = await service.create_key(
            users[k['user']]['userId'],
            k['name'],
            permissions=k['permissions'],
            team_id=org['teams'][k['team']]['teamId'],
            endpoints=k.get('endpoints'),
        )
        keys[k['id']] = {
            'user': k['user'],
            'team': k['team'],
            'org': k['org'],
            'key': full_key,
            'keyId': info.get('id'),
        }

    return {'users': users, 'orgs': out_orgs, 'scopedKeys': keys}


def main() -> None:
    spec_path, out_path = sys.argv[1], sys.argv[2]
    with open(spec_path) as f:
        spec = json.load(f)
    fixtures = asyncio.run(build(spec))
    tmp = out_path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(fixtures, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, out_path)
    print(
        f'fixtures: {len(fixtures["users"])} users, {len(fixtures["orgs"])} orgs, {len(fixtures["scopedKeys"])} scoped keys'
    )


if __name__ == '__main__':
    main()
