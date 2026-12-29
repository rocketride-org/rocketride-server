# Agent: RocketRide Images

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-image_generate_local.webhook_1`, for each image it generates on the local image model. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the RocketRide Images node (`rocketride.image_generate_local`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves both of the node's models (`stabilityai/stable-diffusion-xl-base-1.0`, the default, and `segmind/SSD-1B`).
- **Connection:** none. The model runs on the engine's own GPU, or on the model server when the engine is started with one.
- **Answer:** one image item, stored under the caller's `.tmp/` folder and given as its path and a link, unless the question asks for `inline`. While it works the node sends `media_status` events.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
