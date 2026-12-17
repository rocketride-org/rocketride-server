# Agent: OpenAI-Compatible API

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-openai_api.webhook_1`, for each turn it sends to an OpenAI-compatible server. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the OpenAI-Compatible API node (`rocketride.llm_openai_api`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every model the server offers. The node has no default model: a call that names none is refused.
- **Connection:** the pipeline holds no key and no URL. Each call runs on the caller's own OpenAI-compatible connection (the server's URL and its key), the one chosen for this pipeline in Agent Connections.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
