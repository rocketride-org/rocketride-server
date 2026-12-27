# Agent: Nebius

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-nebius.webhook_1`, for each turn it sends to Nebius. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Nebius node (`rocketride.llm_nebius`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every Nebius model.
- **Connection:** the pipeline holds no key. Its node names its connection, `"connection": "Nebius"`, and each call runs on the caller's own Nebius connection of that name, else their home team's, else the workspace's.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
