# Agent: GMI Cloud

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-gmi_cloud.webhook_1`, for each turn it sends to GMI Cloud. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the GMI Cloud node (`rocketride.llm_gmi_cloud`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every GMI Cloud model.
- **Connection:** the pipeline holds no key. Each call runs on the caller's own GMI Cloud connection, the one chosen for this pipeline in Agent Connections.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
