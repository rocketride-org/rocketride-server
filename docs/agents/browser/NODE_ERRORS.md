# Custom node errors and fixes

Find the message, apply the fix, then check_node, publish_node and test again.

## From check_node

Each line is "ERROR <code> <file>:<line>" and a sentence that says what to change. Do what the sentence says. WARNING lines do not block a publish. The codes that come up most:

- Y2: a method name the engine never calls. Rename it to the exact name given.
- Y3, Y4: "lanes" in services.json and the methods in IInstance.py disagree. Change one to match the other.
- Y5, Y6: self.preventDefault() is missing, or inside a try. Make it the last line of the method, after the try/except.
- Y8: the image or audio method lost its BEGIN, WRITE, END shape. Copy writeImage again from the image_info template.
- Y9: a setting is read that "properties" does not declare, or self.config and self.settings are swapped.
- S7, Y11: a secret is in a file or a setting. Read NODE_SECRETS.md.

## From publish_node

- "Permission 'node.publish' denied": the user needs that permission on a team. Tell them to ask their organization's admin, and stop.
- "Uploading a node requires a registered developer id": the user must claim one. Stop.
- "must be DEV.<name>, in lowercase": the folder name is wrong. It is DEV__NAME, lowercase, two underscores.
- "has no .rrnode marker": copy .rrnode from the template; it is a hidden file.
- "was built for node contract ...": .rrnode must hold "contract":2 as a number.
- "has no services.json" or "holds 2 services files": keep exactly one services.json at the top.
- "protocol must be DEV.NAME://" or "path must be nodes.DEV__NAME": copy that exact text into services.json.
- "has no IInstance.py": the file name is exact and sits at the top of the folder.
- "does not compile: ... (line N)": a Python syntax error. Fix that line of that file.
- "is not a package name": requirements.txt holds a URL, a path, "@" or an option. Keep plain names.
- "requirements go at the top of the node": move requirements.txt out of the sub-folder.
- "The engine refuses the definition of ...": services.json holds something the engine does not know. The sentence names it: often a word in "capabilities", or a property without "name" or "type".
- "is a node the platform provides": choose another NAME.

## From the run

- "is not published to you": publish first, or the provider is misspelled. It is "DEV.NAME", with a dot.
- "names its node ... without its namespace": write the provider as "DEV.NAME", not "NAME".
- A setting is refused as unknown at start: "config" holds a key that "properties" does not declare. Fix the name in the pipeline, or add the property and publish again.
- The answer holds your input as well as your result: a lane method does not end with self.preventDefault().
- The answer is the input, unchanged: the method name is misspelled, or "lanes" names a lane your code has no method for.
- The answer is empty: the code sends on a lane that "lanes" does not list as an output, or the response node takes another lane than the one you send.
- The answer is {"error": "..."}: your own code caught a failure. Read the text; fix the logic or the setting.
- "ModuleNotFoundError": add the package to requirements.txt, publish again.
- "AttributeError ... settings" or a name "not declared": the code reads self.settings.<name> for a name "properties" lacks.
- The run fails with another Python error: read the log (RUN_AND_DEBUG.md). The last line that names IInstance.py or IGlobal.py is yours to fix.
- A new version seems ignored: a run still uses the old one. Terminate every run that uses the node, then use again.
- The first run is slow: packages are installing or a model is downloading. Wait a few minutes once; do not publish again.
