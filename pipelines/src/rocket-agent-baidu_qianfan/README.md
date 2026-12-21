# Agent: Baidu Qianfan

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-baidu_qianfan.webhook_1`, for each turn it sends to Baidu Qianfan. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Baidu Qianfan node (`rocketride.llm_baidu_qianfan`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every Baidu Qianfan model.
- **Connection:** the pipeline holds no key. Each call runs on the caller's own Baidu Qianfan connection, the one chosen for this pipeline in Agent Connections.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
