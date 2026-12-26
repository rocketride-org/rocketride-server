# Agent: Amazon Bedrock

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-bedrock.webhook_1`, for each turn it sends to Amazon Bedrock. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Amazon Bedrock node (`rocketride.llm_bedrock`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every Bedrock model.
- **Region:** the caller's AWS connection's (its `region` field, `us-east-1` unless the connection says another). A model without a profile in that Region's geography is refused by the node, in its own words.
- **Connection:** the pipeline holds no key. Its node names its connection, `"connection": "AWS"`, and each call runs on the caller's own AWS connection of that name, else their home team's, else the workspace's.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
