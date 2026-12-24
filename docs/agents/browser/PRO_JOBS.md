# Professional jobs: many items, exact numbers, proof

For work counted, measured or matched at volume: lab images, recordings, price lists.

**Order of work. The screen comes last.**

1. Write the node or pipeline that does the hard part. It runs on the server, not in app code.
2. Publish it, run it on samples with known answers (section 2), and fix it until it is right.
3. Only then create the app around it.

A screen with example numbers is not done. Never ask for known counts. For pictures or recordings, once the selftest passes call ask_sample, run try_sample on your node, look at its overlay numbers, and fix it.

## 1. Pick the method, not a chatbot

| The job | Method that holds up | Where |
|---|---|---|
| Count or measure many similar things in a picture | classical image processing at full size, never shrunk. Real images are dim, grey and blurred: use the brightest channel, never one color, and no fixed pixel sizes. Cut with Otsu's threshold, not a number or percentile of your own. Typical radius r from the median blob area; smooth the distance map by about r/3 before picking peaks (unsmoothed, one object counts as several), peaks at least 0.6r apart | a node from image_info, with scipy, or `from ai.common.opencv import cv2` |
| Find moments in recordings | webhook `audio` -> rocketride.audio_transcribe -> its `documents` output -> your small node -> prompt -> LLM -> response_answers. The node (lanes documents in, text out) writes one line per sentence, `[24.4s] what was said`, from `getattr(doc.metadata, 'time_stamp', None)` (an object, so `.get` fails; None on the first: 0). `text` has no times, and an LLM fed that invents them. Start with the default transcription model: the largest costs about 30 times more | a node from web_api |
| Spot odd readings, or forecast | rolling median, seasonal comparison | a node, with numpy |
| Known objects, outlines | HF_MODEL.md | |

The LLM is for judgement and wording: what a threat sounds like, the summary.

## 2. Prove it before you hand it over

Give the node a second way in: when it receives the text `selftest`, it builds 3 messy samples in memory, easy, crowded and awkward (touching items, uneven light, greyscale, smaller, near-miss names), runs the **same function** on them, and returns expected and found. Off by more than 5%, or the user's sample mostly unmatched? Fix the method and publish again, three rounds at most, then build the app and say what is off. The selftest must go through the real path, from file bytes to the returned result, drawing included: draw on a copy (`np.array(img)`), because `np.asarray` of a picture cannot be written to. Keep the counting or matching in the node, not in the app. Publish after your last edit to the node, or the app cannot use it. Report how many of the user's own rows matched. For recordings, test the LLM step with a timed transcript: one real case, one that only sounds like it, one hard.

Tell the user the plain result; ask them to try ten first.

## 3. Build what the job needs

- **Many files:** choose hundreds at once, 3 at a time, progress, retry for failures.
- **Proof:** draw the positions over the picture, or jump the player to the times.
- **Doubt:** a list of the uncertain ones; a person's correction is saved and wins.
- **Records:** date, file, result, who corrected it, CSV download. Save as RECIPE_APP.md says.
