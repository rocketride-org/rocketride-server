# Agent: Gemini Video

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-video_generate_gemini.webhook_1`, for each video it generates on Gemini. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Gemini Video node (`rocketride.video_generate_gemini`), then the answers.
- **Model:** a per-call parameter (`model`); the node offers `models/gemini-omni-1.2-flash`. The shape, resolution and length are the node's defaults: 16:9, 720p, 10 seconds.
- **Connection:** the pipeline holds no key. Its node names its connection, `"connection": "Google API key"`, and each call runs on the caller's own Google connection of that name (in its API key mode, holding a Gemini API key: the node takes that mode alone, so its connection's name is the Google standard name then the mode's title), else their home team's, else the workspace's: the same connection the Gemini LLM pipeline uses.
- **Answer:** the model's text and the MP4, in its order; the video stored under the caller's `.tmp/` folder and given as its path and a link, unless the question asks for `inline`. While Gemini makes and prepares the video the node sends `media_status` events; there is no time limit while Gemini says it is working.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
