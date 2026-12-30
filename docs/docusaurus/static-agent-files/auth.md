# RocketRide authentication for agents

This file says how an agent gets a credential for RocketRide today. It follows the section order of the auth.md convention. Where RocketRide does not offer a step, the section says so, so an agent does not guess at an endpoint.

The same steps for people, with commands, are in the agent onboarding skill: https://docs.rocketride.ai/agent-onboarding/SKILL.md

## Discover

- RocketRide Cloud serves MCP over streamable HTTP at `https://api.rocketride.ai/mcp`. A request with no credential gets HTTP 401 with a `WWW-Authenticate: Bearer` header whose `resource_metadata` names the OAuth protected-resource metadata, which is where an OAuth-capable MCP client starts sign-in.
- A local engine serves MCP at `http://localhost:5565/mcp` and takes the key set on the engine with `RR_APIKEY`.
- The hosted MCP server takes browser sign-in (OAuth) first: the client opens the browser and a person signs in. A client that cannot open a browser sends an `rr_` API key as `Authorization: Bearer rr_...`. The CLI and SDKs use an `rr_` key.

## Pick a method

| Method | Who acts | Use when |
| ------ | -------- | -------- |
| OAuth from an MCP client | A person signs in when the client opens the browser | An MCP client that can open a browser, such as Claude, Cursor or VS Code |
| API key from the web app | A person creates it, the agent receives it as `ROCKETRIDE_APIKEY` | Headless agents, CI, scripts, the CLI and SDKs |
| `rocketride login` | A person signs in in a browser on the same machine | The agent uses the CLI or an SDK on a machine with a browser |
| Local engine key | The person or agent that starts the engine chooses `RR_APIKEY` | A local engine, no RocketRide Cloud account |

## Register

An agent cannot create a RocketRide Cloud account or its own key. A person signs in at https://cloud.rocketride.ai. There is no way to run a pipeline on RocketRide Cloud without a sign-in or a key.

Reading these public docs needs no credential. Running a pipeline does.

## Claim

A person creates a key in the web app under **Settings > Account > API Keys** and gives it to the agent. Keys start with `rr_`. Put the key in the environment of the shell the agent runs in:

```bash
export ROCKETRIDE_APIKEY=rr_...
```

Never print the key, commit it, or paste it into a chat log.

## Exchange

`rocketride login --uri https://api.rocketride.ai` opens the sign-in page in a browser on the same machine, and after sign-in saves a new `rr_` key to `.env`. Against a local engine, `rocketride login` takes the engine's API key instead of a browser sign-in.

A headless agent has no browser, so it passes the key it was given: `rocketride login --uri https://api.rocketride.ai --apikey rr_...`. The flag skips the browser sign-in and the prompt. The command connects once with the key to check it, and only then saves the address and key to `.env` (the development pair, copied into the deployment pair unless `--no-deploy` is set). It does not save them if git tracks `.env` or does not ignore it. Without `--apikey`, a headless run against a self-hosted engine fails with "An API key is required in non-interactive mode"; against RocketRide Cloud it starts the browser sign-in, which a headless agent cannot finish.

An agent does not trade a claim token for a key, because RocketRide offers no such endpoint today.

## Use the credential

- MCP over HTTP: after browser sign-in, the client sends its own token to `https://api.rocketride.ai/mcp`. With a key, send `Authorization: Bearer $ROCKETRIDE_APIKEY` instead.
- CLI and SDKs: `ROCKETRIDE_APIKEY`, plus `ROCKETRIDE_URI` for a local engine.
- A pipeline that calls a model provider takes the provider key from a connection, not from the RocketRide key. The model node names the connection in its config (`"connection": "Anthropic"`), and the person adds a connection by that name in **Settings > Agent Connections**.

## Errors

| Response | Meaning |
| -------- | ------- |
| HTTP 401 from `/mcp` with `{"status":"Error","error":{"error":"Access denied"}}` | No credential, or one that was refused. The `WWW-Authenticate` header tells them apart: with no credential it has no `error`; for a refused one it has `error="invalid_token"` and the reason in `error_description`, which is `Invalid or revoked API key` for a bad key on RocketRide Cloud |
| HTTP 401 with `Access denied` from `/task`, `/task/data` or `/webhook` | No key, an empty key, or a key that is not valid for this engine |
| `Invalid API key` when `rocketride login` sends a key to a local engine | The engine did not accept the key; nothing was saved |
| `Sign-in was rejected: <reason>` from `rocketride login` against RocketRide Cloud | The browser sign-in failed or was declined; nothing was saved |
| `The pipeline needs a credential for "<id>"` | A node names a connection that the person, their home team and their workspace do not have, or names none; the person adds a connection by the name the node gives |

## Revocation

A person revokes a key under **Settings > Account > API Keys**. Revoke a key that was pasted into a chat or committed by mistake.

## Payment

A person manages billing and credits in the web app. RocketRide has no agent-side sign-up or payment endpoint to document here.
