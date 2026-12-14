"""Stand-in for the datacore provisioner: one PostgreSQL database and role per tenant.

Usage: engine broker.py <port>   (env: RRV_BROKER_TOKEN, RRV_PG_ADMIN_DSN, RRV_PG_HOST_PORT)

It answers the engine's contract in ai.account.base.resolve_db_dsn: POST /provision and
POST /lookup with a Bearer token and {"tenant_id"} or {"scope", "org_id", "owner_id"},
returning {"database", "role", "dsn", "created"}. The real provisioner also hardens
catalogs, pools through pgbouncer, sweeps and dumps tenants; this one does none of that.
"""

import hashlib
import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg2
from psycopg2 import sql

TOKEN = os.environ['RRV_BROKER_TOKEN']
ADMIN_DSN = os.environ['RRV_PG_ADMIN_DSN']
HOST_PORT = os.environ['RRV_PG_HOST_PORT']


def tenant_key(body: dict) -> str:
    if 'tenant_id' in body:
        return f'org:{body["tenant_id"]}'
    return f'{body["scope"]}:{body["org_id"]}:{body["owner_id"]}'


def names(key: str) -> tuple[str, str, str]:
    digest = hashlib.sha256(key.encode()).hexdigest()
    password = hmac.new(TOKEN.encode(), key.encode(), hashlib.sha256).hexdigest()
    return f't_{digest[:24]}', f'r_{digest[:24]}', password


def ensure(key: str, create: bool) -> dict | None:
    database, role, password = names(key)
    conn = psycopg2.connect(ADMIN_DSN)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT 1 FROM pg_database WHERE datname = %s', (database,))
            exists = cur.fetchone() is not None
            if not exists and not create:
                return None
            if not exists:
                cur.execute('SELECT 1 FROM pg_roles WHERE rolname = %s', (role,))
                if cur.fetchone() is None:
                    cur.execute(sql.SQL('CREATE ROLE {} LOGIN PASSWORD %s').format(sql.Identifier(role)), (password,))
                cur.execute(
                    sql.SQL('CREATE DATABASE {} OWNER {}').format(sql.Identifier(database), sql.Identifier(role))
                )
                cur.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(database)))
        if not exists:
            tenant = psycopg2.connect(ADMIN_DSN.rsplit('/', 1)[0] + f'/{database}')
            tenant.autocommit = True
            with tenant.cursor() as cur:
                cur.execute('CREATE EXTENSION IF NOT EXISTS vector')
            tenant.close()
    finally:
        conn.close()
    dsn = f'postgresql://{role}:{password}@127.0.0.1:{HOST_PORT}/{database}'
    return {'database': database, 'role': role, 'dsn': dsn, 'created': not exists}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        if self.headers.get('Authorization', '') != f'Bearer {TOKEN}':
            return self.reply(401, {'error': 'bad token'})
        route = self.path.rstrip('/').rsplit('/', 1)[-1]
        if route not in ('provision', 'lookup'):
            return self.reply(404, {'error': f'no route {self.path}'})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
            result = ensure(tenant_key(body), create=route == 'provision')
        except (KeyError, ValueError) as exc:
            return self.reply(400, {'error': str(exc)})
        if result is None:
            return self.reply(404, {'error': 'no such tenant database'})
        self.reply(200, result)

    def do_GET(self):  # noqa: N802
        self.reply(200, {'ok': True}) if self.path == '/health' else self.reply(404, {})

    def reply(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        sys.stderr.write('broker: ' + (fmt % args) + '\n')


if __name__ == '__main__':
    ThreadingHTTPServer(('127.0.0.1', int(sys.argv[1])), Handler).serve_forever()
