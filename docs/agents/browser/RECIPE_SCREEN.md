# App screen: work out what it is, then shape it

Read RECIPE_UI.md first.

## 1. What is this thing?

Answer in the comment under the mood line: what is it, what is on screen most of the time, what do their hands do? `// It is: a piano trainer. On screen: the keyboard and falling notes. Hands: on the keys`.

Then shape it like the best real thing of that kind. An instrument fills the screen, a drawing tool is mostly canvas, a kiosk has three huge buttons. None is a header with cards.

**Two things in one request?** The one they came for gets the screen; the other joins its world. A piano trainer with a chatbot: the chat is the teacher beside the piano, a real model (RECIPE_APP.md) told which notes they just missed.

**Asked for a famous game, character or product by name?** Build an original of the same kind with its own name, art and sound. Say so in one line.

For office work, proven starting points:

- clearing a pile: a narrow list, the open item large beside it, its decision buttons always in view
- one thing in, one answer out: a large drop area; the result takes over the same space
- looking things up: search, dense rows, a side panel for the open row
- how is today going: one sentence, one huge number, then what needs action

## 2. What makes it theirs

- **The headline is today's news from their data**, with the count in the accent: "3 pallets need a damage call." On a first visit it says what the screen does for them, in their words. Never the app's name or a slogan.
- **One thing nobody else would have**, drawn from their data: a 12-month rail of lease dates, the damaged-case count 60px tall.
- **One big thing, then smaller ones.** Side-by-side areas are `display: 'flex', flexWrap: 'wrap', gap: 24`; the main one `flex: '2.4 1 440px'`, the other `flex: '1 1 280px'`, both `minWidth: 0`. Equal cards only for equal things: `gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 280px), 1fr))'`.
- **Lists are rows**, not a card each: name left, the number that matters right, a 1px line between, the open row marked with an accent edge.
- **Pictures:** the user's photo large, beside what was read from it.

## 3. First visit and phone

- **Empty is designed.** On a first visit the main action is the screen: a drop area or button block at least 160px tall across the main column. Hide what cannot work yet: no zero counters, no search over nothing, no made-up rows. One sentence says what will appear.
- **Phone first screen** shows the headline, the main action and the start of the real content.
- **Decisions stay reachable:** `position: 'sticky', bottom: 0` on a paper background for the buttons that finish the job.
- **Draw every state:** loading, working, done, failed, nothing found.

## 4. Shell pieces

- **Shell** for what is hard to get right: `DataGrid` (over 20 rows), `Modal`, `DetailPanel`, `InputField`, `DropZone`, `ToggleGroup`, `showToast`, `Button`. **Your own** for the main feature, headline, figures, pictures.
- Photo picker: `DropZone`, or a `<label>` styled as a button around `<input type="file" accept="image/*" hidden />`.
- Props: search ROCKETRIDE_UI_COMPONENTS.md for `### Name`.
- They read variables. Set them in the theme, or on a `<div style={...}>` around one piece:

| Variable | Changes |
|---|---|
| `--rr-ui-primary-bg`, `--rr-ui-primary-fg` | main buttons |
| `--rr-ui-btn-h`, `--rr-ui-radius-sm` | button height, corners |
| `--rr-ui-card-bg`, `--rr-ui-card-border`, `--rr-ui-head-bg` | `Card` |
| `--rr-bg-paper`, `--rr-border`, `--rr-brand` | tabs, drop areas, menus |
| `--rr-color-success`, `-warning`, `-error`, `-info` | badges, banners |

- `InputField`, `Checkbox`, `Disclosure` take `style`. On `Button` or `Card` it is a type error.
- The theme stops at your app's edge; the sidebar and toasts keep RocketRide's colors. Up to five areas: your own tabs. `<AppLayout sidebar={...}>` only for many, with `style={theme}` on what you pass.
