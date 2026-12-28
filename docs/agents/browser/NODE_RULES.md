# Custom node rules

Each rule is one a working node keeps. check_node finds most breaks of them before you publish.

## Files

- The folder is nodes/DEV__NAME and holds .rrnode, __init__.py (one comment line), services.json, IInstance.py. Optional: IGlobal.py, requirements.txt, your own helper .py files.
- Exactly one services.json. Its "protocol" is "DEV.NAME://", its "path" is "nodes.DEV__NAME", "node" is "python", "register" is "filter".
- IInstance.py defines class IInstance(IInstanceBase). IGlobal.py, if present, defines class IGlobal(IGlobalBase). The class names are exact.
- Import your own files with a dot: from .helper import x. No other node's code can be imported.

## Lanes

- "lanes" maps each input lane to the lanes you send: { "image": ["text"] }. Lanes: text, table, questions, answers, documents, image, audio, video.
- For each input lane write the method write<Lane> (writeText, writeImage, writeQuestions). There is no process() or run(). A wrong name is never called and gives no error.
- Send each result with self.instance.write<Lane>(...). Calling self.writeText(...) inside writeText calls itself for ever.
- End every lane method with self.preventDefault(). It works by raising, so it must be the last line and outside any try. Without it the next node gets the input as well as your result.
- A tool node has "lanes": {}, "classType": ["tool"], "capabilities": ["invoke"], and a method marked @tool_function that takes (self, args) and returns its answer. A tool never calls preventDefault.

## Images, audio, video

- A file arrives as several calls of writeImage(self, action, mimeType, buffer): AVI_ACTION.BEGIN, then WRITE one or more times, then END.
- On BEGIN the buffer describes the file; it is not file bytes. Start an empty bytearray there, add buffer on WRITE, do the work on END.
- To send a file, call forward_enriched_image(self.instance, None, 'image/png', data, origin='generated') from ai.common.avi.descriptor (forward_enriched_audio for audio). Never self.instance.writeImage(data).

## Settings

- Declare every setting in "properties". Read it as self.settings.<name> in IInstance and self.config.<name> in IGlobal. Reading a name that is not declared fails the run.
- IInstance has no self.config, and IGlobal has no self.settings.
- A property with "param": true can change per call: read it only as self.settings.<name>.
- "capabilities" takes only known words. Use [], ["invoke"] for a tool, ["gpu"] for a model.

## What lives where

- An IInstance lives for one call. Keep per-call values on self (as buf in the templates).
- IGlobal is built once and shared: load a model or open a client in beginGlobal, close it in endGlobal, use it as self.IGlobal.<name>. Never store a call's data there or at module level.
- To remember something between calls use self.state.put('NAME.key', value) and self.state.get('NAME.key'). To keep a file use self.files.write('NAME/file.png', data); self.files.get_url('NAME/file.png') gives a link.
- Load a model only as the hf_model template does (ai.common.models). Do not import torch or transformers yourself, and do not call from_pretrained.

## Errors

- An exception that leaves a lane method fails the whole run. Wrap your own logic in try/except and send {"error": "..."} as the result, as web_api does.
- A tool returns {"error": "..."} so the agent can read it and try again.
- print() is not shown to the user. Send text on a lane.

## Secrets and packages

- No key, token or password in any file, and none as a setting: see NODE_SECRETS.md. No os.environ.
- requirements.txt sits at the top of the folder: one plain package name per line, version optional. No URLs, paths, "@" or options such as -r.
- Call the web with urllib_opener() from ai.common.utils.outbound, as web_api does. Start processes and threads only with self.process.run(...) and self.process.thread(fn).
