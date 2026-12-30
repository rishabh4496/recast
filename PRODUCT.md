# Recast — Product

## What it is

Recast is a local face-swap studio for photos and videos. It runs on the user's own computer (engine, GPU, files) and is used from the desktop web app, from a phone browser, or from the Android app. Nothing leaves the machine.

## Who it is for

People who swap faces in their own media and want to see what they are doing: preview a frame, tune the look, queue many clips, leave it running overnight. They are not engineers. Every word on screen is plain language, and every error says what happened and what to do next.

## Design mode: Operate

The visitor completes a task. Scanability, consistency and the real usage scene lead; decoration never competes with the work.

- **Studio** is the main surface: cast on the left, stage in the middle, settings on the right, timeline below.
- **Editor**, **Batch**, **Face sets** and **Settings** are task pages on the same shell.
- **Phone** (`web/src/phone`) is a separate, touch-first shell with five tabs: Swap, Files, Queue, Results, Settings.

Ambition shows as precision and restraint: patterns people already know (tabs, sheets, toggles, queues) earn their place.

## Identity (keep)

- **16 themes**, each a full set of CSS tokens: Nebula, Biolume, Noir, Solar, Glacier, Candy, Synthwave, Sakura, Forest, Ember, Royal, Mint, Terminal, Desert, Ocean, Paper. Nine are dark (Nebula, Biolume, Noir, Synthwave, Forest, Ember, Royal, Terminal, Ocean) and seven are light (Solar, Glacier, Candy, Sakura, Mint, Desert, Paper).
- **3D scenes** (`web/src/scene`) move behind the bar and panels. They are part of the product's character.
- **Lite mode** turns the scene, motion and backdrop blur off. It must look finished, not broken, and it is the answer for weak GPUs, long renders and people who prefer calm.

## Principles

1. **The work first.** The stage, the queue and the results are always clearer than the chrome around them.
2. **Plain words.** Short active sentences. No raw server messages shown to people.
3. **Safe to leave.** Long jobs survive a closed tab; the queue, pause and overnight plan are visible and reversible.
4. **Readable everywhere.** Every theme, including the light ones and Lite mode, meets the floors in `DESIGN.md`.
5. **Same icon language.** Navigation and header controls use one set of line icons (`web/src/ui/Icons.tsx`), not emoji.

## Out of scope for the UI layer

Engine, API, store and server behaviour. Visual and interaction polish never changes what a job does.
