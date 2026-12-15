"""Ask the search pipeline each question the way the catalog command does, and print every row with its list ranks.

Usage: echo '{"pipe", "audiences", "queries", "limit"}' | RRV_KEY=<key> engine scores_index.py <uri>

Each question goes through ``catalog_search.query_index``, the catalog command's own call, as
RocketRide (RRV_KEY), within the audiences given. With a limit above the index's row count every
row of both lists comes back, each with its merged score and its rank in the keyword and the
meaning list (None for a list that does not hold it), so one search gives all three orders.
Prints one JSON list, one {"query", "rows"} per question; never a key.
"""

import asyncio
import json
import os
import sys

from ai.modules.task.catalog_search import query_index


async def main() -> None:
    uri = sys.argv[1]
    ask = json.loads(sys.stdin.read())
    os.environ['RR_MCP_SEARCH_KEY'] = os.environ['RRV_KEY']
    out = []
    for query in ask['queries']:
        rows = await query_index(uri, ask['pipe'], ask['audiences'], query, ask['limit'])
        out.append(
            {
                'query': query,
                'rows': [
                    {
                        'id': (row.get('metadata') or {}).get('objectId'),
                        'parent': (row.get('metadata') or {}).get('parent'),
                        'score': row.get('score'),
                        'keywordRank': (row.get('metadata') or {}).get('keywordRank'),
                        'meaningRank': (row.get('metadata') or {}).get('meaningRank'),
                    }
                    for row in rows
                ],
            }
        )
    print(json.dumps(out))


asyncio.run(main())
