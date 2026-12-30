- **VS Code extension (sign-in, Settings and the sidebar)**: webviews receive the extension's messages again;
  sign-in, Save in Settings and the sidebar no longer time out.
- **VS Code extension (a refused sign-in or key)**: Settings says in the panel of the connection mode in use
  that the saved sign-in or key was not accepted and what to do, in place of a green check or a red banner;
  saving a new credential after a refusal connects.
- **VS Code extension (checking a server address)**: a server that did not answer is reported as not
  answering, not as "not a RocketRide server".
- **VS Code extension (Choose a plan)**: the link opens Billing and the plan selector every time, and a
  module that needs a plan offers Subscribe.
- **VS Code extension (modules that need a plan)**: File Explorer, SQL Explorer and Server Monitor load for
  an account that has the plan.
- **VS Code extension (Server Monitor)**: the page shows the engine map instead of waiting for it, and a
  module's tab shows its name, not its id.
- **Playground (VS Code extension)**: the Playground, and any chat that shows status while it waits, works
  in the VS Code extension: a question no longer fails with "pipe(..., onSSE)() is available only in the
  root realm", and the status lines show while the answer is prepared.
- **Playground (header)**: the header follows who answers: it changes from "your Play run" to the published
  version and its rung when that version takes over, and back.
- **Pipeline canvas (which run, and Stop)**: a source node says which of your runs is serving it, your Play
  run or the version you published to @me, and its Stop ends exactly that run. Stopping a published run no
  longer leaves the button on Stopping…, and the canvas Stop can no longer end a different run than the one
  shown.
- **Pipeline canvas (node title bar)**: the title bar no longer runs past the edge of its node in VS Code.
- **Publish dialog (connections)**: a connection's sentence keeps a readable width; its buttons go under it
  when they do not fit beside it.
- **Assistant (first screen)**: the prompt field is hidden while the connect-a-model card is open.
- **TypeScript client (disconnect after a refused login)**: `disconnect()` and `detach()` close the
  connection a `persist: true` client reopened after the server refused its login; `isConnected()` is false
  afterwards.
- **VS Code extension (Settings after connecting)**: Subscribe no longer says checkout is unavailable when
  Settings was opened before the connection was made.
- **VS Code extension (a refused sign-in or key, other modes)**: the notice is shown only on the connection
  that was refused, not on another mode picked without saving.
- **Assistant (first screen, focus)**: after a model is connected or changed, typing goes to the prompt again.
