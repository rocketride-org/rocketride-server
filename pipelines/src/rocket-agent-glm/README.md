# Agent: GLM (Z.ai)

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-glm.webhook_1`, for each turn it sends to GLM (Z.ai). It is not meant to be opened or run by hand.

- **Flow:** webhook, then the GLM (Z.ai) node (`rocketride.llm_glm`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every GLM (Z.ai) model.
- **Connection:** the pipeline holds no key. Each call runs on the caller's own GLM (Z.ai) connection, the one chosen for this pipeline in Agent Connections.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
