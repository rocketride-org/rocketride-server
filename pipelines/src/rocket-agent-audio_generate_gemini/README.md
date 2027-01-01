# Agent: Gemini Speech

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-audio_generate_gemini.webhook_1`, for each clip of speech it generates on Gemini. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Gemini Speech node (`rocketride.audio_generate_gemini`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every Gemini speech model (`models/gemini-3.8-flash-tts` by default). The voice is the node's default, `Kore`.
- **Connection:** the pipeline holds no key. Its node names its connection, `"connection": "Google API key"`, and each call runs on the caller's own Google connection of that name (in its API key mode, holding a Gemini API key: the node takes that mode alone, so its connection's name is the Google standard name then the mode's title), else their home team's, else the workspace's: the same connection the Gemini LLM pipeline uses.
- **Answer:** one WAV clip, stored under the caller's `.tmp/` folder and given as its path and a link, unless the question asks for `inline`. While it works the node sends `media_status` events.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
