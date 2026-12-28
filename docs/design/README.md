# Dashboard design (Phase 4)

The reference is `prototype.html`: open it in a browser, sign in with `demo`. It is a
throwaway mock (fake data, Google-hosted fonts); this file is the spec the React build
follows. Agreed with the user on 2026-12-05.

## Principle

The UI itself stays standard and functional: tables, forms, buttons, and state you
can read at a glance. The identity sits on top of that and is drawn in pixels: the
wordmark, the state sprites, the loader, the timelines and the corner shape. When a
pixel treatment makes something harder to read, the treatment goes. Hestia also has
to look different from moire, the user's other app, so it avoids moire's dark purple
theme, icon rail and glassy panels.

## Wordmark

- "Hestia" in hand-drawn pixel letters (variant A, 2-pixel stems, cap height 7),
  sheared about 11° for the italic. Drawn by `wordmark.js`; port it as a component.
  No font: the user rejected Pixelify Sans's epsilon-like `e`.
- The dot of the i is a four-point sparkle drawn in half-size pixels. It twinkles
  every few seconds and on hover, and stays still under `prefers-reduced-motion`.
- At 40 px and up (login, boot) the mark gets a one-pixel dithered drop shadow. At
  header size the dither turns to mush, so the header mark has the star only.
- No logo tile next to the name. Where only a square fits (favicon), use the
  star alone.
- Boot / app-loading: letters drop in one by one, the star pops last, the pixel
  loader below.

## Colour

No brand hue: colour only ever means state. Blue as a primary colour and purple
(moire) are out. Ink on white, with neutrals cooled to sit with Hestia herself (navy
hair, blue-grey dress shading) and the wordmark in her hair navy. Night is charcoal,
not navy. Small text (`ink-3`, state colours as text) reaches 4.5:1 on `bg` and `surface`.

| Token | Day | Night |
|---|---|---|
| `bg` / `surface` / `sunk` | `#f4f5f7` / `#ffffff` / `#ebedf1` | `#121316` / `#1a1b1e` / `#222428` |
| `ink` / `ink-2` / `ink-3` | `#17181d` / `#515562` / `#666a79` | `#ecedf0` / `#aeb0ba` / `#8d909c` |
| `line` / `line-2` | `#e0e2e7` / `#cdd0d8` | `#2a2c31` / `#3a3d44` |
| `awake` | `#18a058` | `#3ccf7d` |
| `change` (waking, going to sleep, queued, idle running out) | `#bc7600` | `#f0a92a` |
| `fail` | `#d4372c` | `#f2615a` |
| `sleep` | `#7d818d` | `#838794` |
| state as small text: `awake-t` / `change-t` / `fail-t` | `#127a45` / `#9a5b00` / `#c42d24` | the fill colours |
| `cell` (asleep strip blocks, idle countdown) | `line-2` | `line-2` |
| `field` (idle input border) | `#858995` | `#6c707b` |
| fleet bar, asleep slot | `sleep`, white text | `sleep`, dark text |
| wordmark letters / dither (`wm-ink`, `wm-shadow`, opaque) | `#1a1c2e` / `#a4a7b7` | `#ecedf0` / `#535762` |

The theme is System (follow the OS; the default until one is picked), Day or Night,
remembered in the browser: a System / Day / Night icon switch in the login page's top-right
corner, and a menu under the top bar's theme button (its icon shows the choice). Primary buttons are ink. The favicon's
resting colour follows `wm-ink`. On login, the conjured star lands gold (her magic's
colour) for one beat, then settles to the letters' colour; gold appears nowhere else,
since amber means waking.

History: until 2026-12-05 the neutrals were warm greys (`bg #f4f4f2`, `ink #121212`,
`ink-3 #95948f`, lines `#e2e1dd` / `#cfcec9`; night `#121211` / `#eeede8`). Next to the
mascot they read as a different art style, and `ink-3` and the day state colours as
text failed 4.5:1. Codex reviewed the change; its token values were adopted.

## Type

IBM Plex Sans for everything; IBM Plex Mono only for literal values (upstreams,
paths, commands, revisions). Pixel type is for the wordmark only: it made digits
unreadable (`2` looked like `8`). Self-host the fonts (the tailnet may be offline).

## Shape

Pixel-notched corners instead of rounded ones: 3 px on buttons, 2 px on panels,
inputs, alerts, tags (a `clip-path`; drop it on focused inputs so the ring shows).
Flat surfaces, 1 px lines, no shadows except the toast.

## Pixel elements

Each of these carries information.

- State sprites on a 7×7 grid at integer scale (3 px per pixel in lists,
  6 px in the service header): sun = awake (rays flicker while requests are in
  flight), moon = asleep, × = failed, ? = unknown, plug = not managed (proxy only).
  Always next to a text label.
- The pixel loader (3×3 cells lighting in turn): waking, going to sleep, buttons
  and checks in progress, app loading. Reversed for going to sleep.
- A "last 6 hours" strip per service: one block per 10 minutes. Ink = awake,
  amber = waking, red = failed start, blank = asleep, hatched = no history (before
  the in-memory history starts: after a restart, or a busy service's capped log),
  hollow = not managed (`driver: none`: Hestia only forwards requests, so it has no history).
  Large version with a time axis and legend on the service page.
- The idle countdown: one pixel segment per minute left, amber near the end.
- The status bar: a 5 px strip under the top bar with one block per service in its
  state colour (changing ones blink, unknown is a checkerboard). It grows on hover to
  show the names over the page; each block links to its service. Shows the whole
  fleet from any page. Blocks update in place on refresh, so keyboard focus survives.
- Wake and sleep transitions, played once when a service changes state: the sun
  rises in, the moon settles in with a small turn, and the newest strip block
  stamps in on wake. Stepped animation, about 0.8 s, none under reduced motion.
- Empty states (no services, nothing has woken up yet): Hestia peeks over the
  panel's top edge, looking around (below).
- Favicon: the star, coloured red when something needs attention, amber while
  something is changing, ink otherwise. The tab title counts issues: "(2) Hestia".

## Hestia

The mascot: Hestia herself, pixel art in colour, drawn by `hestia.js` (port it as a
component; `hestia-sprites.html` shows every frame). Adult proportions, navy twin
tails, white dress, blue ribbon. A grid of palette characters, auto-outlined, drawn at
integer scale (2× in the app). She's decoration that carries mood, never the only
place a fact lives. Stepped frame animation; under reduced motion each animation
holds one frame.

- **Status line.** She peeks over its top edge at the left: head and shoulders
  behind it, gloved hands curled over it in front. Her mood follows the fleet:

  | Mood | When | Look |
  |---|---|---|
  | alarmed | a service failed or its state is unknown | jolts up once, then stays wide-eyed with a red "!" and a sweat drop |
  | busy | something is waking or going to sleep, or requests are queued | eyes darting, a sweat drop running down |
  | dozing | everything she manages is asleep | chin on her arms, z's |
  | quiet | otherwise (awake services just serving: nothing for her to do) | eyes closed, breathing; opens them now and then |
  | curious | the live connection dropped | looking left and right |

  An alarm shows at once; other moods hold at least 3 s so a brief change doesn't
  make her twitch. One-shot animations wait for the boot screen to go. Hidden at
  760 px and below (no room over a phone's list).
- **Speech bubble.** Hovering her (her head and shoulders above the status line,
  worked out from the pointer position: she never takes clicks from the page) shows
  a pixel text box with the facts behind her mood, in her voice: "piper-tts won't start: command_failed, exit 1.", "Waking comfyui, 3
  requests waiting.", "All quiet: 3 awake, 1 asleep. whisper goes to sleep in 4m
  48s.", "I've lost the connection...". Facts that are on the page anyway; the
  bubble gathers them. It stays current while open.
- **Empty states.** She peeks over the empty panel's top edge, looking around. Only
  one Hestia on screen at a time: the status-line one hides meanwhile.
- **Starting-up page** (the proxy's page for a sleeping service, D31). No panel and no
  bar. Under the wordmark, Hestia stands three-quarters to a little machine on a
  workbench that fades into the page, winding its key with her whole weight. Each
  push clicks and lights a lamp; the machine's eyes open as it wakes. Under the
  bench the service's name, in pixel letters of the wordmark's make, is the loader:
  grey asleep, ink soaking through it with progress and stopping short of full, a
  hop along the letters on each click. With no past start to measure against, one
  lamp and the ink run through on repeat. Below it one plain line: "4s elapsed so
  far, usually takes 5s" ("1m 05s" from a minute, no seconds from ten minutes).
  Ready: green lamps and a cheer before the page reloads into the app. Failed: the
  spring jumps out, she starts back, then worries; the name turns red and slumps,
  with the reason and "Try again" once the backoff ends. Reduced motion shows stills.
  Code: `src/wake/scene.ts`; prototype: `docs/design/effects` on branch
  `design/effects` (`windup`).
- **Login.** Waist-up behind the sign-in form's top-left corner, clear of the
  letters (the form's top edge crosses her below the waist ribbon; 72 px between
  wordmark and form). She cups a light at her chest, raises her hand, and a gold
  trail arcs over the word to the i, where it becomes the wordmark's star: gold for
  a beat, then the letters' colour. About 2 s to the star, played each time the
  login page is entered (after the boot screen), then she idles, blinking. Under
  reduced motion she simply stands there with the star in place. The wordmark is
  64 px here (52 px under 420 px wide). The boot screen stays the wordmark and
  loader: it's too short for her to be seen.
- **Night.** Her outline is near-black, which vanishes on charcoal, so at night
  the outline on the outer side of her hair takes her hair highlight (`--rim`,
  `#566aa8`) and the tails keep their shape.

Rejected: standing on the i or pushing its dot into place (the dot sits too high to
read what she's doing, and her body crowds the letters), a full-body pose, a flame
instead of the sparkle.

## Screens

- Top bar: wordmark, tabs (Services, Activity, Config), search (`/`),
  theme (system / day / night), sign out, then the status bar. No side rail.
- Status line: a 28 px footer in mono, always visible, with Hestia peeking over
  its left end. Connection (the only place it shows), config revision, uptime, the edit level ("edits up to
  routing"), service count, and the key hints.
- Services: status filter (All / Awake / Changing / Asleep / Issues), then a
  table: sprite and name with upstream, state label and a one-line reason, the
  6-hour strip, in flight, queued (zeros faded), idle countdown, start / stop /
  restart icons (disabled when not possible).
- A request count stays up for 2 s after the last request ends, on every page, so
  a client polling with short requests reads as steady "Serving 1" rather than
  flickering with "Idle 0s". Stop and restart dialogs use the exact count.
- Keyboard on Services: ↑/↓ (or j/k) move a selection shown as pixel corner
  brackets, Enter opens, s / x / r start, stop, restart. On a service page the same
  keys act on it and Esc goes back. Moving the mouse hides the brackets.
- Service page: header with big sprite, state and reason, upstream, driver and
  readiness tags, actions, the big 6-hour strip; the last error or problem as an
  alert with its hint and backoff; stats (in flight, queued of limit, sleeps in, last
  start, requests); start/stop history ("Woke up: a request came in, took 6.8 s");
  settings summary with a health check button.
- Config: service list (sprites, error counts), then the form. It opens with a
  sentence saying what the settings add up to, followed by one setting per row (name and
  purpose left, control right) grouped by decision: address, lifecycle, idle policy,
  readiness. Wording is formal and impersonal: standard terms, no "it" or "you". Timeouts, limits and exit codes fold under Advanced,
  whose line names the ones changed from their defaults. Settings that don't apply are
  left out. Durations are a number and a unit, commands one line with shell quoting.
  Fields above the edit level are disabled with a lock and one explanation at the top;
  per-field errors; the "changed on disk, reload" banner; both revisions in the
  form header when the form revision differs from the known running revision.
- Activity: one 6-hour lane per managed service, stacked on a shared time axis, so
  you can see what was awake at the same time; below it, the retained starts and
  stops across managed services, newest first.
- Login: large wordmark with Hestia conjuring its star, API key field, inline
  errors and the rate-limit message. Behind it, a few faint pixel stars and a
  dithered horizon.

## Dialogs

Confirmations are a pixel text box: double border, notched corners, the text
typed out quickly (Enter finishes it, reduced motion shows it at once), a blinking
▼. Used when an action needs a choice, not for every click:

- Stop or restart a service with requests in flight or queued: "Stop when they
  finish" (the default, D24 drain), "Stop now" (forced), Cancel. Open websockets
  are named apart ("2 open sockets"; "Stop when they close", or "when they end"
  with requests too): they don't end on their own.
- While a stop waits, the state reads "Waiting for sockets to close" (or
  "Waiting for requests to finish"), the note counts them ("2 sockets open, 1
  request in flight"), and the waiting action's button becomes "Stop now" /
  "Restart now" (the server names the waiting action, so another client's
  restart is overridden as a restart): a confirm that says the sockets close
  and requests in flight may break ("Keep waiting" cancels), then the same
  action with `force=true`.
- Keeping a busy service off: the same question as Stop.
- Discarding config edits.

"Keep off" on the service page stops the service and refuses requests until
"Resume" (or Start). A held service that is down reads "Kept off", with the note
"Requests do not start it". A tunnel that is down replaces the note under the
state ("Tunnel down: exit 255") and gets an alert on the service page. The Idle
column also counts down to the idle command, then says how it went.

Esc or a click outside cancels.

## Connection lost

When the live stream drops, the page keeps the last known state but fades it:
colours desaturate and a light 25% dither (one pixel in four) covers the content,
so it still reads but clearly isn't live. A banner says so, the live indicator and
status line show "Reconnecting" with the loader, and actions are disabled until
the stream is back. On reconnect the state is refetched and a toast says so. In the
prototype, `?offline` starts in this state and clicking Live toggles it.

Labels use plain states ("Awake", "Waking", "Going to sleep", "Waiting for sockets
to close", "Waiting for requests to finish", "Asleep", "Failed", "Unknown", "Not
managed"); actions keep the API's names (Start, Stop, Restart).

## Backend notes for P4

- The 6-hour strip and history use recent operations. The backend retains 50
  per service in memory and sends up to 10 per service in the SSE snapshot.
  The dashboard merges stream data with per-service history. A busy service may
  have less than 6 hours of history. A gateway restart clears it.
- Lock state comes from `GET /api/v1/config` (`edit_level`, `tiers`), so locked
  fields are shown before saving.
- `invalid_config` gives one message per service (`errors`: id → message).
  The editor puts recognized `field: message` parts beside their controls,
  including nested timeout paths and list item errors. Cross-field failures
  and unrecognized locations appear at the top of the selected service's form.
  The picker counts both kinds of error for each service.
- The status line gets `uptime_s` from `GET /api/v1/metrics` and advances it
  between samples. The running revision comes from the SSE snapshot and later
  `config.changed` events.

## Prototype flags

`?noboot` skips the boot screen, `?theme=night` starts in night mode, `?offline`
starts disconnected, `?empty` removes all services, `?mood=quiet|busy|dozing|alarmed|curious`
fixes Hestia's status-line pose; her bubble still tells the real state (the demo data otherwise keeps her alarmed: one
service has failed and one is unknown).
