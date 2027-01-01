# Agent: Gemini Images

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-image_generate_gemini.webhook_1`, for each image it generates on Gemini. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Gemini Images node (`rocketride.image_generate_gemini`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every Gemini image model (`models/gemini-nano-banana-3` by default).
- **Connection:** the pipeline holds no key. Its node names its connection, `"connection": "Google API key"`, and each call runs on the caller's own Google connection of that name (in its API key mode, holding a Gemini API key: the node takes that mode alone, so its connection's name is the Google standard name then the mode's title), else their home team's, else the workspace's: the same connection the Gemini LLM pipeline uses.
- **Answer:** the model's text and images, in its order; each image stored under the caller's `.tmp/` folder and given as its path and a link, unless the question asks for `inline`. While it works the node sends `media_status` events.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
