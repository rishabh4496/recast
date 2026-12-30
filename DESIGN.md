# Recast — Design

Mode: **Operate**. See `PRODUCT.md` for who and why. This file is how the interface is built.

## Token system (`web/src/theme/themes.css`)

Components only use variables, never raw colours. Each theme sets, on `[data-theme="<id>"]` of the root element:

| Token | Role |
|---|---|
| `--bg` | Page background (gradient). |
| `--ink`, `--ink-2`, `--ink-3` | Text: main, secondary, tertiary. |
| `--panel`, `--raise`, `--raise-2`, `--line` | Surfaces (semi-transparent), hover/raised fills, borders. |
| `--accent`, `--accent-ink` | Primary action and the text on it. |
| `--hot`, `--hot-ink` | Attention (busy, paused, drafts) and the text on it. |
| `--ok`, `--bad` | Success and error text/borders. |
| `--radius`, `--radius-s` | Corner shape; a theme's personality (Terminal 0px, Candy 34px). |
| `--blur`, `--shadow` | Glass depth. `--blur` is `0px` in Noir, Terminal, Paper and in Lite mode. |
| `--font-display` | Heading face; body is Manrope, mono is JetBrains Mono. |

`color-scheme` is `light` or `dark` per theme. Add a theme by adding one block; no component changes.

## 3D scene identity and Lite mode

- The scene (`web/src/scene`) renders behind everything at `z-index: 0`; the shell sits above it. A soft panel-coloured scrim behind the top bar keeps the engine status and GPU meter sharp.
- Panels sit **flat**. They are not tilted in CSS; depth comes from the scene and from cards rising on hover.
- **Lite mode** (`[data-calm]` on the root): scene unmounted, animations and transitions reduced to 0.01ms, `--blur: 0px`, and `backdrop-filter` off everywhere so no GPU blur compositing happens. Floating surfaces (menus, toasts, phone sheets) get an opaque ground so they stay readable without blur.
- `@media (prefers-reduced-motion: reduce)` applies the same motion cuts without changing the theme or the scene setting.

## Accessibility floors

- **Contrast ≥ 4.5:1** for text and for text on chips/badges, in every theme, on every ground (page background at its darkest stop, `--panel`, `--raise`, `--raise-2`). The seven light themes (Solar, Glacier, Candy, Sakura, Mint, Desert, Paper) were re-tuned for this (`--ink-2`, `--ink-3`, `--ok`, `--accent`, `--hot`, `--bad`); `.ctl-badge-ready` mixes `--ok` towards `--ink` to stay above the floor.
- **Touch targets** on the phone: interactive controls ≥ 44px, primary actions (swap, connect, confirm) ≥ 48px, ≥ 8px between neighbouring buttons or chips. Small round buttons draw a smaller circle inside a 44px tap area.
- **Text**: nothing under 12px in the phone UI, including tab labels, badges, captions and fingerprints. Tab labels stay visible (the *Show tab labels* setting).
- **Names**: icon-only or narrow-bar buttons carry an `aria-label` next to `title`. Decorative icons are `aria-hidden`. Empty time fields show "Off" and are named "Pause the queue at" / "Start the queue again at".
- Focus rings use `--accent`; state is never colour-only (`aria-pressed`, `aria-current`).

## Iconography

`web/src/ui/Icons.tsx`: one family, 24px grid, single **1.75px** stroke, round caps and joins, `currentColor`, `aria-hidden="true"`.

Studio, Editor, Batch, FaceSets, Settings (pages) · Lite, Layout, Effect, Theme (header) · Swap, Files, Queue, Results (phone tabs). Use `<Icon name="…" />`. The visible word stays next to the icon wherever there is room. Emoji remain only as decoration inside content (cards, empty states, toasts), never as navigation or header controls.

## Phone shell (`web/src/phone`)

Touch-first, one column, bottom tab bar, bottom sheets. Safe-area insets come from `--safe-*`. Pairing errors are mapped by HTTP status (409 off/limit, 410 expired, 429 too many tries, 401 invalid) and never show the server's raw message. A 401 from any request, including XHR uploads, returns the phone to the pairing screen.
