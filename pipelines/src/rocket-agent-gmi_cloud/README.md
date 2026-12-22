# Agent: GMI Cloud

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-gmi_cloud.webhook_1`, for each turn it sends to GMI Cloud. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the GMI Cloud node (`rocketride.llm_gmi_cloud`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every GMI Cloud model.
- **Connection:** the pipeline holds no key. Its node names its connection, `"connection": "GMI Cloud"`, and each call runs on the caller's own GMI Cloud connection of that name, else their home team's, else the workspace's.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
