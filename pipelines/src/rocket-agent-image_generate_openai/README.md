# Agent: OpenAI Images

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-image_generate_openai.webhook_1`, for each image it generates on OpenAI's Images API. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the OpenAI Images node (`rocketride.image_generate_openai`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every image model the node offers (`gpt-image-2.6-flare`, the default, `gpt-image-2.6-sunburst`, `gpt-image-2.5-flare` and `gpt-image-2.5-sunburst`).
- **Connection:** the pipeline holds no key. Its node names its connection, `"connection": "OpenAI"`, and each call runs on the caller's own OpenAI connection of that name, else their home team's, else the workspace's: the same connection the OpenAI chat pipeline uses.
- **Answer:** one image item, stored under the caller's `.tmp/` folder and given as its path and a link, unless the question asks for `inline`. While it works the node sends `media_status` events.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
