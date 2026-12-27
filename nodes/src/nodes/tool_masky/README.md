# tool_masky

A RocketRide node for Masky AI avatars, used as an agent tool over the Masky API or as a pipeline step that turns text into talking heads and clips. It can also generate images and run live-conversation turns.

## About Masky

Masky is the third-party AI avatar platform this node invokes over its REST API at `https://masky.ai/api`. An avatar combines a face, a voice and a personality; Masky renders it as audio, a lip-synced talking head or a scene video, generates and edits images, and hosts live conversations with an avatar. Renders are billed in Masky credits.

## What it does

The node has two roles. Bound to an agent, it exposes 29 Masky functions under the `masky` namespace (26 by default, because the three delete tools need `allowDelete`). Placed in a pipeline, it runs one configured action on each non-empty text record (empty or whitespace-only records do nothing). For talking head, scene video and image it renders, waits, downloads the finished file and streams it downstream, so the output outlives Masky's signed URL. For live it sends the record as turns of a live conversation and writes only a receipt. Choose it over `cloud_tts` when the voice should belong to an avatar or come with a face, and over `video_composer` when the clip itself must be generated rather than stitched from existing frames.

Every paid call is estimated first and refused before any request when the estimate exceeds **Max Credits per Call**. The node is marked experimental.

## Lanes

Each text record runs the configured **Pipeline Action**. Talking head writes `video` or `audio`, scene video writes `video`, image writes `image`, and every action writes one JSON receipt on `text`. Live writes only the receipt. Media streams declare their byte count on BEGIN.

| Lane in | Lane out | Description |
|---|---|---|
| `text` | `video` | Talking head or scene clip, downloaded from Masky. |
| `text` | `audio` | Voice-only talking head, downloaded from Masky. |
| `text` | `image` | Generated or edited image, downloaded from Masky. |
| `text` | `text` | One JSON receipt per record (job id, status, media details, estimated and charged credits). |
| `questions` | `video` | Question text, handled as `text`. |
| `questions` | `audio` | Question text, handled as `text`. |
| `questions` | `image` | Question text, handled as `text`. |
| `questions` | `text` | One JSON receipt per record. |
| `answers` | `video` | Answer text, handled as `text`. |
| `answers` | `audio` | Answer text, handled as `text`. |
| `answers` | `image` | Answer text, handled as `text`. |
| `answers` | `text` | One JSON receipt per record. |

The incoming text is not passed through. Empty records are skipped without a request.

## As a tool

The server name defaults to `masky`, registering the functions below as `masky.<function>`. Pipeline agents address them as `<node id>.<server name>.<function>`, where the node id is this node's id in the pipeline (for example `tool_masky_1.masky.generate_video` for a node with id `tool_masky_1`). Agent calls ignore **Pipeline Action** and its settings: an argument a call leaves out takes the default documented below (720p draft, 5 s, 24 fps, 16:9, literal text mode, default engines, private share), never a pipeline setting. Default Avatar, Language, the cost cap and the timeouts do apply to agent calls. Default Look applies only to `speak` and `create_conversation`; `generate_video`, `set_stream_identity` and `set_conversation_look` use a look only when the call passes one. Render functions return a receipt: `{generation_id, kind, status: queued|running|done|failed, media: {mime, url?, url_expires_at?}, estimated_credits, credits_charged, elapsed_sec, warnings, error?}`. With **Include Media URLs in Tool Results** off, `url` and `url_expires_at` are removed from every result.

| Function | Description |
|---|---|
| `masky.list_avatars` | Lists your avatars, optionally with public ones. |
| `masky.get_avatar` | Gets one avatar with its looks. |
| `masky.create_avatar` | Creates a new avatar. |
| `masky.rename_avatar` | Renames one of your avatars. |
| `masky.train_avatar` | Starts Gem training for an avatar. |
| `masky.set_avatar_public` | Makes an avatar public or private. Making it public needs `allowPublicSharing`. |
| `masky.get_stream_identity` | Reads the account's stream identity. |
| `masky.set_stream_identity` | Sets or clears the account's stream identity. |
| `masky.list_voices` | Lists preset and custom voices. |
| `masky.set_avatar_voice` | Attaches a voice to an avatar. |
| `masky.list_looks` | Lists an avatar's looks. |
| `masky.add_look` | Registers a new look from a public image URL. |
| `masky.speak` | Renders speech as a talking-head video or audio. |
| `masky.generate_video` | Renders a scene video. |
| `masky.generate_image` | Generates an image. |
| `masky.edit_image` | Edits or composes images. |
| `masky.get_generation` | Checks a render by job id. |
| `masky.estimate_cost` | Estimates a render's credits; makes no render request. |
| `masky.create_conversation` | Starts a live conversation. |
| `masky.set_conversation_visibility` | Makes a conversation public or private. Making it public needs `allowPublicSharing`. |
| `masky.send_turn` | Sends one turn into a live conversation. |
| `masky.get_turns` | Reads a conversation's turns. |
| `masky.set_conversation_look` | Changes the look a conversation shows. |
| `masky.delete_conversation` | Deletes a conversation and its turns. Only available when `allowDelete` is enabled. |
| `masky.delete_turn` | Soft-deletes one turn. Only available when `allowDelete` is enabled. |
| `masky.restore_turn` | Restores a soft-deleted turn. |
| `masky.bind_agent` | Binds an external agent to an avatar over Nostr. |
| `masky.get_binding` | Reads an avatar's agent binding. |
| `masky.unbind_agent` | Removes an avatar's agent binding. Only available when `allowDelete` is enabled. |

### `masky.list_avatars`

Optional `include_public` (default false) adds other users' public avatars after your own, without duplicates; optional `query` keeps avatars whose name or handle contains it, ignoring case. Returns `{avatars: [{avatar_id, name, handle, voice_id, public, own, image_url?}], count}`; `image_url` appears only with Include Media URLs on. An avatar with a null `voice_id` cannot speak until a voice is attached.

### `masky.get_avatar`

Pass exactly one of `avatar_id`, `handle` or `twitch_name`. Returns the avatar's `avatar_id`, `name`, `handle`, `voice_id`, `personality`, `public`, `own` and `image_url?`, plus `looks: [{look_id, is_primary, created_at, url?}]`. Masky has no lookup by id, so an id is matched against your avatars and then the public ones.

### `masky.create_avatar`

Required `name` (up to 80 characters) and `image_url` (a public http(s) face image). Optional `personality` (up to 4,000 characters), `voice_id`, `knowledge_urls` (up to 10 public URLs) and `public` (default false). Masky has no edit endpoint, so every call creates another avatar. Returns `{avatar_id, name, voice_id, public}`.

### `masky.rename_avatar`

Required `avatar_id` (one of your avatars) and `name` (1 to 80 characters, checked before the request). An avatar whose name is locked to a linked Twitch account is refused with "This avatar's name is locked to its linked Twitch account; change it on Twitch or masky.ai." Read-only mode blocks it. The endpoint comes from Masky's answers to our questions and isn't in the published OpenAPI spec yet. Returns `{avatar_id, name}`.

### `masky.train_avatar`

Required `avatar_id`. Starts Masky "Gem" training from the avatar's personality and knowledge URLs. Masky reports only "trained or queued", so progress cannot be polled. Returns `{avatar_id, status: requested, note}`.

### `masky.set_avatar_public`

Required `avatar_id` and `public` (true or false). Public avatars can be rendered by other Masky users. Returns `{avatar_id, public}`.

### `masky.get_stream_identity`

No arguments. The stream identity is the one avatar and look used for stream overlays; it is set per account, not per avatar. Returns `{stream_identity: null or {avatar_id, look_id, display_name, voice_id, updated_at, url?}}`.

### `masky.set_stream_identity`

Pass `avatar_id` (one of your avatars) with an optional `look_id` or `look_url`, or `clear: true` on its own to remove the identity. Returns the stored stream identity, or null once cleared.

### `masky.list_voices`

Optional `query` keeps voices whose name contains it, ignoring case; optional `include_custom` (default true) controls whether the account's custom voices are listed with the presets. Returns `{voices: [{voice_id, name, kind: preset|custom}], count}`.

### `masky.set_avatar_voice`

Required `avatar_id` and `voice_id` (from `list_voices`). Returns `{ok, avatar_id, voice_id}`.

### `masky.list_looks`

Required `avatar_id`. A look is a registered still image the avatar renders with. Returns `{avatar_id, looks: [{look_id, is_primary, created_at, url?}], count}`. See [Looks and job ids](#looks-and-job-ids).

### `masky.add_look`

Required `avatar_id` and `image_url` (a public http(s) image up to 12 MB; Masky has no upload). Returns `{avatar_id, look_id, url?}`.

### `masky.speak`

Required `text`, up to 500 characters. Optional `avatar_id` (defaults to **Default Avatar**), `output` (`video` for a lip-synced talking head, the default, or `audio`), `look_id` or `look_url`, `language`, `text_mode` (`literal` or `personality`) and `wait_for_completion` (default false). The estimate uses Masky's billing formula: seconds estimated from the text as `max(1, round(characters / 15))`, times the rate, plus 0.001 for the text step. With `text_mode` `personality` Masky bills the rewritten line, whose length is unknown, so the estimate assumes the full 500 characters (0.8755 credits for a video, which passes the default 1.0 cap; a lower cap refuses it). Returns a receipt with `spoken_text`, `share_url` and `reused`. Without waiting, the receipt is `queued`, unless Masky answers at once (for example a reused identical request), when it is `done`; check a queued job with `get_generation`. A video job whose video fails but whose audio rendered returns `failed` with the audio attached as media.

### `masky.generate_video`

Required `prompt`, up to 2,000 characters. Scene video is not lip-synced; use `speak` for a talking head. Optional:

- `image_url` (a public image to animate) or `look_id`/`look_url` (needs `avatar_id`), plus `last_frame_image_url` for the closing frame.
- `speech_text` (up to 300 characters, spoken in the avatar's voice; needs a voiced avatar and sets the length) or `audio_url`.
- `duration_sec` (1 to 20, default 5), `resolution` (`720p` or `1080p`), `fps` (24 or 48), `aspect_ratio`, `seed`, `draft`, `silent`, `expand_prompt` and `share` (`private` or `public`).
- `wait_for_completion` (default false). Renders take up to about three minutes.

Returns a receipt with `share_url`.

### `masky.generate_image`

Required `prompt`, up to 2,000 characters. Optional `engine` (`default` or `ideogram`, about 3× the price) and `aspect_ratio`. Images return immediately with status `done`.

### `masky.edit_image`

Required `prompt` (the instruction) and at least one image: `image_url` and/or `images`, up to 5 public http(s) URLs in total, for example to combine references. Optional `engine` (`default` or `qwen`, about 3× the price; `qwen` takes at most 2 images) and `aspect_ratio`. Returns immediately.

### `masky.get_generation`

Required `generation_id`, as returned by a render (`speak:...`, `video:...`, `image:...`). A raw Masky id also works with `kind`. Optional `wait_for_completion`. Image results exist only for the current run; see [Looks and job ids](#looks-and-job-ids).

### `masky.estimate_cost`

Required `kind`: `speak`, `video`, `image` or `turn`, plus that call's parameters (speak: `text`, `output`, `text_mode`; video: `duration_sec`, `resolution`, `draft`, `speech_text`, `audio_url`; image: `engine`, and `image_url` for an edit; turn: `text`, `mode`, `output`, `reinterpret`). Makes no render request; it may read Masky's free pricing once per run. Returns `{kind, estimated_credits, basis, price_table_date, verified, cap, within_cap}`.

### `masky.create_conversation`

Optional `avatar_id` and `look_id` or `look_url`. Starts a live conversation that viewers can follow on a share page and a live page, for example as an OBS overlay. New conversations are private. Returns `{conversation_slug, conversation_id, share_url, live_url?}`; `live_url` carries a viewer token, so treat it as private.

### `masky.set_conversation_visibility`

Pass `slug` or `conversation_id`, plus required `public` (true or false). Returns `{conversation_slug, conversation_id, public}`.

### `masky.send_turn`

Pass `slug` or `conversation_id`, plus required `text` (up to 500 characters). Optional:

- `mode`: `chat` (the avatar answers, the default) or `speak` (it says the text).
- `output`: `audio` (the default) or `video`.
- `reinterpret`: speak mode only; lets the avatar rewrite the text in its own voice.
- `wait_for_agent`: wait until the turn renders. Waiting needs the slug (or a conversation created or looked up by slug in this call); with only an unknown `conversation_id`, the result says it did not wait.

Turns are charged after they render, with the same formula as `speak`. Chat and reinterpreted turns are estimated as if the avatar writes 500 characters, because their length is unknown (0.8755 credits for a video turn, 0.0505 for audio). `credits_charged` is null for now: Masky's turn record shows 0 even after the charge lands, so the node does not pass that on. Returns `{turn_id, role, status, user_text, avatar_text, media, share_url, created_at, credits_charged, estimated_credits, conversation_slug, warnings?}`.

### `masky.get_turns`

Required `slug`. Optional `since` (a `turn_id`, or a `createdAt` value in epoch milliseconds written as digits; only later turns are returned) and `limit` (1 to 100, default 20, newest last). Returns `{conversation_slug, turns, count}`.

### `masky.set_conversation_look`

Pass `slug` or `conversation_id`, plus `look_id` or `look_url`. Optional `avatar_id` when the conversation was not created in this call. Returns `{ok, look_id}`.

### `masky.delete_conversation`

Required `conversation_id`. Deletes the conversation and all its turns; deleted conversations can't be recovered. Only available when **Allow deletion** (`allowDelete`) is enabled. The endpoint comes from Masky's answers to our questions and isn't in the published OpenAPI spec yet. Returns `{conversation_id, deleted: true}`.

### `masky.delete_turn`

Required `conversation_id` and `turn_id`. A soft delete: `restore_turn` brings the turn back. Only available when **Allow deletion** is enabled. The node does not offer Masky's permanent purge. The endpoint comes from Masky's answers and isn't in the published spec yet. Returns `{conversation_id, turn_id, deleted: true, restorable: true}`.

### `masky.restore_turn`

Required `conversation_id` and `turn_id`. Restores a turn removed with `delete_turn`. It is a write, so read-only mode blocks it, but it does not need **Allow deletion**. The endpoint comes from Masky's answers and isn't in the published spec yet. Returns `{conversation_id, turn_id, restored: true}`.

### `masky.bind_agent`

Required `avatar_id`, `pubkey` (a 64-character lowercase hex Nostr key) and `relay` (a `wss://` URL). Optional `timeout_sec` (5 to 120), `fallback` (`gemini` or `fail`), `enabled`, `kind` (the Nostr event kind, default 9391) and `extra_tags`. Masky then publishes each conversation turn to the relay for the agent to answer; this function only stores the binding, and running the agent is up to you. Returns `{avatar_id, agent_binding}`.

### `masky.get_binding`

Required `avatar_id`. Returns `{avatar_id, agent_binding}`, where `agent_binding` is null when none is set.

### `masky.unbind_agent`

Required `avatar_id`. Only available when **Allow deletion** (`allowDelete`) is enabled; otherwise it is hidden from the agent and a direct call is refused. Returns `{avatar_id, agent_binding: null}`.

## Configuration

Name the node's Masky connection (see [Authentication](#authentication)), choose the pipeline action, and set the defaults used when a call or record names no avatar or look.

### Pipeline Action

**Pipeline Action** decides what the node does with each record in a pipeline: `talking_head` (the default), `scene_video`, `image` or `live`. The panel shows only the chosen action's settings:

- **Talking head:** Output (video or audio) and Text Mode. The record must be 500 characters or fewer. Estimates follow Masky's billing formula, so any talking-head video up to 500 characters (at most 0.8755 credits) passes the default 1.0 cap.
- **Scene video:** Quality, Aspect Ratio, Frame Rate, Duration, Seed, Silent, Expand Prompt, Share Page, Source Image URL and Speech Line. The record is the prompt, up to 2,000 characters.
- **Image:** Generation Engine, Edit Engine and Source Image URL. The record is the prompt, or the edit instruction when a source image is set.
- **Live:** Conversation, Turn Mode, Turn Output and Wait for Each Turn.

### The node's own settings

**Max Credits per Call**, **Read-only mode**, **Allow deletion**, **Allow public sharing** and the scene video **Share Page** are the node's configuration, read once when the pipeline starts, never parameters of a call: each widens what a call may do with the account's key (spend more credits, write, delete, publish), so a pipeline cannot hand them to its callers, and a call that sends one as a parameter is refused: remove it from the call to complete it. A switch the stored configuration leaves unset takes its default: read-only mode is off (writes allowed), and deletion and public sharing are off. Read-only mode is off only when `readOnly` is `false`, and deletion and public sharing are on only when theirs are `true`. A credit cap that is not a finite number of 0 or more, or a share page other than Private or Public, fails the pipeline's start. The output settings (action, quality, duration, frame rate, aspect ratio, timeouts and the rest) stay parameters of the call.

### Max Credits per Call

A cost guard. A render whose estimate exceeds this value is refused before any request reaches Masky, with a message naming the estimate and the cap. It applies per tool call, and per record in a pipeline: a live record split into several turns is checked as one total. The default is 1.0 credit; 0 turns the guard off. Scene-video estimates use Masky's live pricing, read once per run, but never a rate below the dated price table. A request that Masky answers with a server error is not resent, because the job may already have started and resending could charge twice.

### Read-only mode

When **Read-only mode** (`readOnly`) is `true`, every agent tool that changes or spends anything is dropped from the published set: the agent does not see it in `tool.query`, and invoking it anyway is refused before any request with "This operation is not permitted: the node is configured in read-only mode". That covers creating, training, renaming and attaching voices to avatars, adding looks, setting the stream identity, every render (`speak`, `generate_video`, `generate_image`, `edit_image`), live conversations and turns, visibility changes, agent binding, and deletes and restores. Listing and reading stay available: `list_avatars`, `get_avatar`, `get_stream_identity`, `list_voices`, `list_looks`, `get_generation`, `estimate_cost`, `get_turns` and `get_binding`.

Read-only mode applies to agent tools only. It does not affect the **Pipeline Action**, because a pipeline step that cannot render has no purpose. The default is `false`, so a freshly added node can spend credits; turn read-only mode on explicitly for agents that should only inspect the account.

### Allow deletion

Destructive: enable **Allow deletion** (`allowDelete`) only when the agent is trusted to delete Masky conversations, turns and agent bindings. Deleted conversations can't be recovered. It is off by default, and it is required even when read-only mode is off: without it, the delete tools are hidden from the agent and a direct call is refused with a message naming `allowDelete`.

### Allow public sharing

**Allow public sharing** (`allowPublicSharing`) is off by default. When off, anything that makes content public is refused before any request: `set_avatar_public` with `public: true`, `set_conversation_visibility` with `public: true`, `create_avatar` with `public: true`, `generate_video` with `share: public`, and the scene_video action with **Share Page** set to Public. Making something private is never gated.

### Include Media URLs in Tool Results

On by default. Turn it off on any node bound to an agent: results then carry job ids only, so signed media URLs never enter the model's context. Pipeline receipts always include URLs.

### Default Avatar and Default Look

**Default Avatar** takes an avatar id or `@handle` and is used whenever a call or record names no avatar; talking head and live need one. **Default Look** takes a `look_id` or a look URL; blank uses the avatar's primary image. It is used by `speak` and `create_conversation`, by the talking_head action, and by the live action only when the node creates a new conversation; with an existing **Conversation** slug, that conversation keeps its own look. Scene video uses a look only when one is passed.

### Aspect Ratio

Scene video accepts Masky's seven ratios: `16:9` (the default), `9:16`, `4:3`, `3:4`, `3:2`, `2:3` and `1:1`. Use `9:16` for vertical short-form clips and `1:1` for square feeds.

### Source Image URL

Masky reads images only from public `http(s)` URLs; it has no upload. Scene video animates the image, and Image edits it using the incoming text as the instruction.

### Speech Line

Scene video only: up to 300 characters spoken in the Default Avatar's voice. When set, it decides the clip's length and Duration is ignored. It is not lip-synced.

### Conversation

Live only: an existing conversation slug (`c-..`); every record of every caller goes to it. Blank gives each caller a conversation of their own (see [The caller's live conversation](#the-callers-live-conversation)). Each record is split at sentence boundaries into turns of at most 500 characters.

## Authentication

The node holds no key of its own: it always uses the Masky API key (`mky_...`, from <https://masky.ai/developer>) that a **Masky** connection holds, and reads no environment variable for it. The node never logs the key, and clears it when the pipeline ends. The key is sent as written: a `${...}` in it is text nothing fills, so Masky refuses it as an invalid key. A connection whose key holds `<REDACTED>` (a key taken out of something shared) fails the start, naming the connection.

### Agent Connections

Add a **Masky** connection in Settings → Agent Connections (for yourself, your team or the workspace) and name it in the node's config (`"connection": "Masky"`). The connection holds the key and, optionally, a custom endpoint (another Masky API, such as a staging environment; empty is Masky's own API). The endpoint may be `http://` or `https://`; over `http://` the key travels unencrypted, so use `https://` for anything but a local test server. The node fetches the connection when the pipeline starts and keeps its client, for that caller only, until the pipeline ends; the key goes only to the connection's endpoint, and a caller's live conversations are kept under the connection's account. A pipeline whose node has no connection to be had fails to start with a sentence naming what to do.

## Notes

### Why outputs are downloaded

Masky's media links are signed and expire after about an hour. The pipeline step downloads each finished file and streams the bytes downstream, to `objstore` or `tool_filesystem` for example, so the copy you keep never expires. Tool results only return the link and its expiry.

### Looks and job ids

A look's `look_id` is Masky's asset id. The avatar's primary profile image has none, so the node derives one from a hash of the image URL. Job ids carry their kind (`speak:<id>`, `video:<id>`, `image:<id>`) because Masky polls each kind at a different endpoint. Image results are returned immediately and can't be looked up later: an `image:` id resolves only within the call that created it (see [What a call keeps](#what-a-call-keeps)).

### What a call keeps

A call is one request through the pipeline: one agent run, or one call of the pipeline with its records. Each call keeps its own image receipts, the details of the jobs it started, the conversations it created or looked up and the avatar owners it resolved, and they last only as long as the call. Callers served by one node share its Masky client, built on its connection's key and endpoint, and one read of Masky's public pricing, but never each other's images, jobs or conversations. The live action's own conversation is the one thing kept past the call, in the caller's node state (see [The caller's live conversation](#the-callers-live-conversation)). A later call still checks a speak or video job with `get_generation`, which asks Masky; its receipt then has `estimated_credits` null, and a video's `elapsed_sec` is 0, because those came from the call that started the job.

### Cost and speed

- **Talking head and audio:** Masky bills on estimated seconds from the text, not on the rendered length: `max(1, round(characters / 15))` seconds at 0.0265 credits per second for a talking head (0.0015 for voice-only audio), plus 0.001 for the text step. The node's estimates use the same formula, so they match the charge for literal text; a 223-character line was estimated as 15 s and charged 0.3985. In personality mode Masky bills the rewritten line. Rendering takes about 3× the clip length (46 s for that clip).
- **Scene video:** a 720p draft 5 s clip rendered as 5.04 s (1280×704) in 53 s and cost 0.0756. Masky bills the rendered length, which runs one frame past the request, so scene-video estimates add 0.1 s. Scene video renders at about 10× the clip length, against about 3× for talking heads, so set **Render Timeout** with that in mind.
- **Images:** a default-engine image cost 0.005 and returned in about 3.5 s.
- **Live turns:** each rendered turn is charged with the same formula as speech; a speak-mode audio turn finished in about 14 s. Masky's turn record currently shows 0 for the charge (a Masky bug), so receipts report `credits_charged` as null; the real charge is in the credit ledger on masky.ai.
- **Failed video with audio:** when a talking-head video fails but its audio rendered, Masky charges only the audio.

### The caller's live conversation

With **Conversation** blank, the live action's conversation is the caller's working area. The node creates it on the caller's first record and keeps its slug and id in the caller's node state (key `tool_masky.conversation.<digest of the account, Default Avatar and Default Look>`), so all of that caller's requests, in any pipeline with the same Masky account, avatar and look, go to the same conversation, and no other caller's ever do. Each request finds it again by its slug, and a conversation Masky no longer has (deleted, for example with `delete_conversation`) is replaced by a new one, saved in its place. The read, the check and the save run under the state's lock, so two requests of one caller starting together make one conversation. The saved conversation is kept for seven days after its last use, the longest node state keeps a value; after that the caller's next record starts a new one. A configured **Conversation** always wins and nothing is saved for the caller.

### Live conversations

New conversations start private; use `set_conversation_visibility` to change that. If Masky rejects a turn outright, the pipeline step raises an error and sends no further turns from that record, even with **Wait for Each Turn** off; waiting only changes whether the node also waits for each accepted turn to finish rendering. With **Wait for Each Turn** on, if Masky accepts a turn but returns no turn id to poll, that turn is recorded as `sent`, the record's remaining turns are still sent, and the receipt's `warnings` say which turn could not be confirmed. With waiting off, nothing is polled, so every turn is recorded as `sent` and no warning is added.

### What can be deleted

Masky can delete conversations and their turns (a turn delete is soft and can be restored). It has no delete for avatars, looks or generations, so remove test avatars, looks and renders on masky.ai.

### Not supported

- Tribes and donations exist in Masky's API and are planned follow-ups.
- Making a RocketRide agent the avatar's brain needs a long-running Nostr relay listener and is not part of this node; `bind_agent` only stores the binding.
- The binding test endpoint accepts only a masky.ai login session, not an API key, so there is no `test_binding`.
- There is no OAuth sign-in (the canvas OAuth widgets support only Google, Microsoft and Slack) and no source mode, because Masky cannot push events into RocketRide.

### Manual checks

The automated tests make no paid calls. To check renders by hand:

1. Start a pipeline `webhook → tool_masky → response` (one response per output lane) with a Default Avatar set.
2. Send one short line with talking_head, then with image, scene_video (720p draft, 5 s) and live.
3. Each check costs well under one credit at those settings. Compare each receipt's `size_bytes` with the bytes received.

### What it says about a stream it sends

A media stream carries a description on its `BEGIN`: one JSON object, chosen by the
node that sends the stream. Nothing in the engine requires any key, so a consumer
reads each one with a default. This is what this node sends.

On `audio`, `video` or `image`, for whatever the provider returns:

- `source_mime` — the emitted stream's own mime type; this node's own, not the provider's declared type: fixed for audio and video, and for an image taken from the result URL's extension, defaulting to PNG
- `size` — the stream's byte length; always known: the result is complete before it is sent
- `origin` — how the stream came about; always `generated`
- `stream_index` — which stream of this object, on this lane, counting from 0; the lane's count
- `duration` — playing time in seconds; MEASURED from the downloaded bytes, not taken from the provider, and absent when it cannot be read or does not apply
- `width` — pixel width; measured the same way, and absent the same way
- `height` — pixel height; the same
- `format` — container or codec short name; for audio, `mp3`
- `name` — a name for this output; the job id with the kind's extension, on the `audio` and `video` lanes. The image path sends none, so its name is derived from the object

## Upstream docs

- [Masky developer portal](https://masky.ai/developer)
- [Masky OpenAPI specification](https://masky.ai/api/docs/masky-openapi.json)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `action` | `string` | **Pipeline Action**<br/>What the node does with each text record when it sits in a pipeline. Agent tool calls ignore this; the render settings below apply to the matching action and to the agent tools alike. | `"talking_head"` |
| `defaultAvatar` | `string` | **Default Avatar**<br/>Avatar id or @handle used when a call or pipeline record names none. Find ids with masky.list_avatars. | `""` |
| `defaultLook` | `string` | **Default Look**<br/>A look_id from masky.list_looks, or a look image URL. Blank uses the avatar's default look. | `""` |
| `language` | `string` | **Language**<br/>Spoken language code, e.g. en, es, fr. | `"en"` |
| `readOnly` | `boolean` | **Read-only mode**<br/>When enabled, every agent tool that changes or spends anything (create, train, set, add, speak, generate, edit, conversations and turns, agent binding, visibility, rename, delete, restore) is hidden from the agent rather than merely refused. Listing, get, get_generation and estimate_cost remain. Does not affect the pipeline action. Safe for agents that should only inspect the account. | `false` |
| `allowDelete` | `boolean` | **Allow deletion**<br/>Destructive: enable only when the agent is trusted to delete Masky conversations, turns and agent bindings. Deleted conversations can't be recovered. | `false` |
| `allowPublicSharing` | `boolean` | **Allow public sharing**<br/>Off by default. When off, making an avatar or conversation public, creating a public avatar, and scene video with Share Page Public (agent tools and the scene_video action) are refused. Making something private is never gated. | `false` |
| `maxCreditsPerCall` | `number` | **Max Credits per Call**<br/>Cost guard: refuse any render whose estimate is higher. 0 turns the guard off. | `1` |
| `timeoutSec` | `integer` | **Render Timeout (seconds)**<br/>Longest to wait for a render. Scene video can take about 3 minutes. | `300` |
| `pollIntervalSec` | `integer` | **Poll Interval (seconds)** | `3` |
| `includeMediaUrls` | `boolean` | **Include Media URLs in Tool Results**<br/>Turn off when an agent calls this node: results then carry job ids only, so signed URLs stay out of the model's context. Pipeline receipts always include URLs. | `true` |
| `output` | `string` | **Output**<br/>Talking head: video or voice only. | `"video"` |
| `textMode` | `string` | **Text Mode**<br/>Talking head: Literal reads the text as written; Personality lets the avatar rephrase it in its own voice. | `"literal"` |
| `quality` | `string` | **Quality**<br/>Scene video: draft costs about 40% less; 1080p costs about twice 720p. | `"720p-draft"` |
| `aspectRatio` | `string` | **Aspect Ratio**<br/>Scene video. | `"16:9"` |
| `fps` | `integer` | **Frame Rate**<br/>Scene video. | `24` |
| `durationSec` | `integer` | **Duration (seconds)**<br/>Scene video: 1 to 20. Ignored when a speech line is set; the line sets the length. | `5` |
| `seed` | `integer` | **Seed**<br/>Scene video, optional. The same seed and prompt give a similar clip. |  |
| `silent` | `boolean` | **Silent**<br/>Scene video: render the clip without an audio track. | `false` |
| `expandPrompt` | `boolean` | **Expand Prompt**<br/>Scene video: let Masky enrich the prompt. Turn off to use it word for word. | `true` |
| `share` | `string` | **Share Page**<br/>Scene video: Masky creates a share page for every clip; choose who can open it. | `"private"` |
| `sourceImageUrl` | `string` | **Source Image URL**<br/>Scene video and Image, optional public http(s) image. Scene video animates it; Image edits it, using the incoming text as the instruction. | `""` |
| `speechLine` | `string` | **Speech Line**<br/>Scene video, optional, up to 300 characters. The clip speaks it in the avatar's voice (not lip-synced) and it sets the length. | `""` |
| `engine` | `string` | **Generation Engine**<br/>Image: Ideogram costs about 3x the default. | `"default"` |
| `editEngine` | `string` | **Edit Engine**<br/>Image: used when a source image URL is set. Qwen costs about 3x the default. | `"default"` |
| `conversation` | `string` | **Conversation**<br/>Live: an existing conversation slug (c-..). Blank gives each caller a conversation of their own, created on their first record and kept for their later requests (seven days after its last use); its share and live URLs go out on the text lane. | `""` |
| `turnMode` | `string` | **Turn Mode**<br/>Live: Chat lets the avatar answer the text; Speak has it say the text as written. | `"chat"` |
| `turnOutput` | `string` | **Turn Output**<br/>Live. | `"audio"` |
| `waitForTurn` | `boolean` | **Wait for Each Turn**<br/>Live: wait for each turn to render before sending the next. | `true` |

## Dependencies

- `requests` `>=2.34.2`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_masky)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
