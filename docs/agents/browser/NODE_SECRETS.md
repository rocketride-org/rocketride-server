# Secrets: API keys, tokens, passwords

A node never holds a secret: not in a .py file, not in services.json, not as a setting in the pipeline. The user stores the secret once, as a connection. The node asks for it when it starts.

If the API needs no key, skip this page.

## 1. Declare the connection in services.json

Add a "credentials" block beside "properties". TYPE is a name for this kind of connection, in lowercase: use DEV_NAME.

    "properties": [
      { "name": "units", "type": "string", "title": "Units", "default": "metric" }
    ],
    "credentials": {
      "type": "DEV_NAME",
      "label": "Weather API",
      "description": "The weather API, with an API key.",
      "properties": [
        { "name": "apikey", "type": "string", "title": "API key", "secret": true, "required": true }
      ]
    }

- The secret field goes under "credentials", never under the node's own "properties".
- Do not name any property "connection".

## 2. Read it once, in IGlobal.py

    from rocketlib import IGlobalBase


    class IGlobal(IGlobalBase):
        apikey = None

        def beginGlobal(self):
            creds = self.server.credentials('DEV_NAME')   # the "type" above
            self.apikey = creds.fields['apikey']          # the field's "name"

        def endGlobal(self):
            self.apikey = None

## 3. Use it in IInstance.py

    request = urllib.request.Request(url, headers={
        'accept': 'application/json',
        'authorization': 'Bearer ' + self.IGlobal.apikey,
    })

- Never put the key in an answer, an error message or a log line. Catch the error and send only its type: {'error': type(e).__name__}.
- Never read it from self.settings or self.config: a connection's fields are not settings.

## 4. The pipeline names the connection

The user creates a connection of this type and gives it a name. The node's config names it, first:

    { "id": "n_1", "provider": "DEV.NAME",
      "config": { "connection": "My weather key", "units": "metric" },
      "input": [{ "lane": "text", "from": "webhook_1" }] }

Never ask the user to paste a key into the chat. Tell them: "Create a connection of type Weather API and tell me its name."

## When it fails

- "CredentialRefused" in the log: no connection of that name, or the user may not use it. Tell the user the server's sentence and stop.
- The run is refused for an unknown key "connection": the "credentials" block is missing from the published version. Add it and publish again.
- check_node says a setting would hold a secret: move that property from "properties" into "credentials"."properties".
