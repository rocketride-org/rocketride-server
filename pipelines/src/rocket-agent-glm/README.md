# Agent: GLM (Z.ai)

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-glm.webhook_1`, for each turn it sends to GLM (Z.ai). It is not meant to be opened or run by hand.

- **Flow:** webhook, then the GLM (Z.ai) node (`rocketride.llm_glm`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every GLM (Z.ai) model.
- **Connection:** the pipeline holds no key. Its node names its connection, `"connection": "Z.ai"`, and each call runs on the caller's own GLM (Z.ai) connection of that name, else their home team's, else the workspace's.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
