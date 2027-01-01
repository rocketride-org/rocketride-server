# Write and publish a custom node

Only when no built-in node or Hugging Face model (HF_MODEL.md) does the job. Never write a node from memory: start from a starter, change it, check, publish, test.

## 1. Start

create_node { "template": "web_api", "name": "leaf_check", "title": "Leaf check" } copies a tested starter into nodes/DEV__NAME, renamed, and returns its code. DEV is the user's developer id; with none it says so: tell the user to claim one and stop.

| The node should | template | Lanes |
|---|---|---|
| call a web API (also one that refuses browsers), or change text | web_api | text in, text out |
| read an image, answer JSON | image_info | image in, text out |
| make an image or a file | make_image | text in, image out |
| be a tool an agent calls | lookup_tool | none |
| run a Hugging Face model | hf_model | HF_MODEL.md |

Other lanes: start from the closest one, then read NODE_LANES.md.

The starter is plumbing, not the answer: write the logic this job needs. Change the method marked CHANGE in IInstance.py, the settings in services.json "properties" ({ "name", "type", "title", "default" }) and requirements.txt.

publish_node publishes to this user alone. A node can also go public, and so can an app that uses it: on RocketRide Cloud, RocketRide reviews it first (a self-hosted server has no review step). Say so when the user wants to share it; never call it public before it is.

## 2. Rules that break a node

NODE_RULES.md has all of them with the reasons. The ones broken most:

- The engine calls only fixed method names: writeText, writeImage and so on. A misspelled one is never called, with no error.
- "lanes" in services.json and the code must agree: a write<Lane> method for each input lane, self.instance.write<Lane>(...) for each output lane.
- self.preventDefault() is the last line of each lane method, outside any try. Without it the input goes out next to your result.
- Settings are self.settings.<name> in IInstance and self.config.<name> in IGlobal. A name that "properties" does not declare fails the run.
- An image or audio file arrives in pieces: BEGIN, WRITE, END. Keep the template's writeImage as it is. The hf_model template's audio lane answers with an error when a model server runs the model.
- An error that leaves a lane method fails the whole run. Catch it and send {"error": "..."}, as the templates do.
- No key, token or password in any file or setting: read NODE_SECRETS.md.
- Load a model or open a client once, in IGlobal.py beginGlobal, never in IInstance.
- Packages go in requirements.txt at the top: plain names, optional versions ("rapidfuzz==3.9.0"). IGlobal.py must install them with depends(), as the starters do.

## 3. Check, then publish

check_node { "folder": "nodes/DEV__NAME" } stops on an upload rule, on what these tools can't pack (a file that is not text, a .env or credentials file, over 200 files, JSON with single quotes), and on what looks like a key, token or password in a file. Everything else it lists is advice on what would likely break when the node runs: fix what applies, then check once more. Then publish_node { "folder": "nodes/DEV__NAME", "message": "First version" }: it asks the user, and each publish is a new version. Terminate any run that uses the node before you publish again.

## 4. Use and test

    { "id": "n_1", "provider": "DEV.NAME", "config": { "timeout": 10 },
      "input": [{ "lane": "text", "from": "webhook_1" }] }

"config" holds the node's settings by name. A tool has no "input": give it "control": [{ "classType": "tool", "from": "<agent id>" }] (RECIPE_AGENT.md). Save the pipeline, then use, send one real input, read the answer, terminate. Compare two or three values with the source, units included (NOAA buoys give wind in m/s, not knots): a node that runs can still be wrong. The first use can take a few minutes while packages install.

## When it fails

NODE_ERRORS.md lists each message and its fix. A run that fails inside the node is in the log (RUN_AND_DEBUG.md). Fix, publish again, test again. After two failed tries, tell the user the exact error and stop.
