# Use a Hugging Face model

A specialist open model does things a general AI does badly: marking where something is, measuring it, listening, or judging thousands of items fast. The user will not know such models exist.

## 1. Which is right?

| The user needs | Use |
|---|---|
| to know what something is, to read, describe, explain or advise | a vision or text LLM. It is usually the better judge: in our bird test it named 8 of 8, a specialist 6 of 8 |
| where it is, how many, how big: boxes, outlines, counts | a specialist: object-detection or image-segmentation |
| speech as text | the built-in audio_transcribe |
| the same narrow label on thousands of items, fast and cheap | a specialist, once it passes section 2 |
| a field the LLM gets wrong when you try it | a specialist |

Built in already: ocr, caption, detect, detect_segment, audio_transcribe; ner and embedding_transformer take a model id in their "custom" profile.

## 2. Find it, and check what it knows

find_model { "search": "bird species", "task": "image-classification" }, then find_model { "model": "<id>", "needs": ["blue jay", "robin", "house finch"] } with answers this user will really meet. **A model that lacks an answer names something else and sounds 99% sure**, so drop it if any common one is missing. Also drop it unless:

- task is image-classification, object-detection, image-segmentation, automatic-speech-recognition (not on RocketRide Cloud: section 4), text-classification, token-classification, summarization or translation
- library transformers, not gated, under 600M parameters, no trust_remote_code
- it states a license; tell the user which

None fits after two searches? Use the LLM and move on; don't mention the search.

## 3. Add it: two calls

create_node { "template": "hf_model", "name": "hf_model", "title": "Hugging Face model" }, then publish_node { "folder": "<the folder it returned>", "message": "First version" }. No edits. One node runs any number of models: each pipeline step sets its own task and model. If it already exists, just use it.

## 4. The pipeline

Images come straight from the webhook's image lane. Audio from its audio lane does not run on RocketRide Cloud, where a model server runs the model and the answer is {"error": "audio is not supported..."}: use audio_transcribe for speech, and tell the user other sound models do not run there. The answer is JSON on the text lane, such as [{"label": ["cat"], "score": [0.97]}]. A label may be a list or a plain string: handle both.

```
{ "id": "hf_1", "provider": "<the provider create_node returned>",
  "config": { "task": "image-classification", "model": "<id>" },
  "input": [{ "lane": "image", "from": "webhook_1" }] }
```

Best of both: send the photo to the model and to a vision LLM in one pipeline, each to its own response node. The model marks and counts; the LLM names, explains and gives the next step. When they disagree, show "not sure".

## 5. Test, then trust

Run it once and read the answer. The first run downloads the model and can take minutes; later ones take under a second. An "error" in the answer means it cannot run here: use the LLM instead.

With no photo from the user, say it still needs a try with one of theirs. Never show a score as proof.

## 6. Tell the user in their words

Say what it does for them: "It outlines each dent and counts them." Name the model and its license in one short line at the end.
