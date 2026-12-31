# 🎭 Recast

Swap faces in pictures and videos, on your own computer. Recast finds every face, follows it through a video
(also from the side, above or below) and puts another face in its place. Nothing is uploaded anywhere.

For personal use. Only swap faces of people who agree to it.

**Needs:** Windows, an NVIDIA graphics card (tested on an RTX 4070 with 12 GB) and at least 12 GiB of free disk space (about 13 GB) when the PyTorch setup step starts. Model downloads use about 2 GB.

## Install and start

### With Pinokio

1. In Pinokio, choose **Download from URL** and paste `https://github.com/rishabh4496/recast`.
   The repository is private, so Pinokio must be signed in to a GitHub account that can see it.
2. Click **Install**. It sets up Python, builds the web page and downloads the models (about 2 GB).
3. Click **Start**, then **Open in Pinokio** or **Open in browser** if Recast does not open by itself.

| Button | What it does |
|---|---|
| Update | Gets the newest version and runs setup. It also replaces an older Python 3.10 environment with Python 3.12 automatically |
| Install again | Checks requirements first, then rebuilds the Python 3.12 environment; your results, face sets, settings and models stay |
| Reset | Removes the installed packages. Results, face sets, settings and models stay |

While Recast runs, Pinokio's terminal shows a live picture: the faces per second, how far the swap is and how long it
still takes, the jobs that wait, the graphics card, and downloads. Click into the terminal to use its keys:

| Key | What it does |
|---|---|
| O | Opens Recast in the browser |
| P | Pauses the running swap, or lets it go on |
| S, twice | Stops the running swap |
| R | Opens the folder with the results |
| T | Next colour theme. It is remembered |
| D | Shows more details |

Set `RECAST_TERMINAL=plain` for simple lines instead. Everything that is left out of the picture is in
`data/logs/details.log`, and what an install or update printed is in `data/logs/setup.log`.

### Stand-alone Windows app

Download `Recast-Setup-v0.4.5.exe`, `Recast-Setup-v0.4.5-1.bin`, and `Recast-Setup-v0.4.5-2.bin` from the [GitHub release](https://github.com/rishabh4496/recast/releases), keep them together, and run the EXE. Setup lets you choose a model folder and optional model packs; the model-light installer downloads standard model weights on first launch. Add a fine-grained GitHub token with read-only **Contents** access in **Settings → About**. Recast then checks for updates and can install an eligible quick patch or the full setup. See [Windows installation and updates](docs/windows-installation-and-updates.md) for the complete steps and the separate portable update path.

### By hand

Needs Python 3.12, Node 22 or newer, and ffmpeg.

```bash
py -3.12 -m venv app/env
app\env\Scripts\activate
python -m server.setup
python -m server
```

If `app/env` exists from an older install, remove that environment before creating it. Pinokio's Install action does this after its preflight checks; its Update action handles the Python 3.10 to 3.12 migration automatically. Results, face sets, settings and downloaded models are kept.

`python -m server.setup` installs only what is missing or changed, so run it again after every `git pull`. With `--all` it
repairs everything.

Recast takes the first free port from 8600 up and prints its address. `--port 9000` picks a port,
`--prepare` only downloads the models and checks the engine.

## Use

1. **Cast → Who appears:** add a picture of the new face, or a saved face set.
2. **Cast → Where:** add the pictures and videos to change.
3. Choose who gets the new face: everyone, the first face, in order, or pick each person.
4. The preview shows the swap on the current frame. Trim the video on the timeline if you like.
5. Click **Swap this video**. The result appears below the button and in `data/output`.

**Batch** swaps many files, each with its own settings. **Face sets** keeps several pictures of one person together,
which gives a better likeness. **Settings** has themes, animations, the output folder and the number of threads.

**Editor** cuts, joins, crops and turns, mirrors, resizes and changes the speed of photos and videos. It also sets the
sound of a video or puts music under it, and saves a frame as a photo, as a file to swap or as a face for the cast.
Open it with **Edit** next to a file in Cast, or on a finished swap. **Swap again** on a finished swap puts that file
back among the files to change. Every edit is a new file in `data/output`; the original files never change.

### Projects

The project button at the top keeps your work: the faces, the files, who gets which face, the settings, the trims and
the painted masks. **Save** (Ctrl+S) writes a project under its name, and it opens as you left it, also after a restart
of the computer. A dot behind the name means there is something new to save. Reloading or closing the page loses
nothing as long as Recast itself keeps running.

A project has its own copy of the files, so you can delete the originals. On the same disk that copy takes no extra
space while the file is also open in Recast.

### Carry on after a stop

A video is saved piece by piece while it is swapped. If you stop it, or the computer restarts, it waits under
**Unfinished** next to the swap button (and in **Batch**): **Carry on** continues from there with the settings it had,
and the finished video looks as if it had never stopped. An unfinished video takes space on the disk until you carry on
or **Throw away**. **Start over** in Batch swaps it again from the first frame. Photos are swapped again from the start.

### Quick draft

**Quick draft** next to the swap button swaps the video at half the size and without an enhancer, in less than half the
time. Use it to see who gets which face, then click **Swap in full quality** on the draft.

### Find problems

**Find problems** on a finished video looks through all frames for a face that got lost, the original face still
showing, a face that looks less like the source, and jumps or flashes. Click one to play it. Tick what bothers you and
swap only those places again: the result is a new file, and the old one stays. For this the original video must still be
in Recast.

### Overnight

**Batch → Queue → Overnight** stops the queue at a set time (after the running swap or right away), starts it again
later, and lets the computer sleep or shut down when everything is done. A message counts down 60 seconds first, with
**Stay awake** to call it off. This choice is for one night: it is off again after a restart of Recast.

### Your phone

Turn on **Settings → Phone → Use Recast on my phone**. Windows may ask whether Python may use the network: allow it for
private networks. Then click **Connect a phone** and scan the code with the camera of the phone.

- **Android:** tap **Get the Android app** on the page that opens, install it, and scan the code again from inside the
  app. Android asks whether the browser may install apps, because the app does not come from the Play Store. The app
  tells you when a swap is done and takes photos and videos from the **Share** menu of other apps.
  The same app is under [Releases](https://github.com/rishabh4496/recast/releases) on GitHub, for phones that are
  signed in to an account that can see this repository. In the Android app, open **Settings → App updates** and enter
  a fine-grained GitHub token with **Contents: read-only** access to this repository once. Recast checks Releases when
  it opens and Android installs a downloaded APK over the current app after the user approves the system prompt.
- **Other phones:** connect right there in the browser.

The browser warns about the connection once, because Recast makes its own certificate. The app does not need the
warning: it remembers the certificate from the code and accepts no other.

On the phone you can swap files of the phone, and files from folders of the computer that you share under **Settings →
Phone**. A phone can look at these folders and swap from them, but not change them. It works in your own network only,
a phone gets in only with a code from the computer, and **Remove** locks it out at once. `android/` has the source.

### Face sets

**Face sets** is a library: search by name, tag or note, sort, mark favourites, and tick several sets to tag, export or
delete them together. **Copy this set** makes a second one to try things with, and **Merge in** adds the pictures of
another set.

**Check** looks at every picture of a set: blurry, dark or small faces, a face turned too far, doubles, and pictures
that show somebody else. It also says how much each picture counts for the new face. A clear picture that agrees with
the others counts more, a blurry one less, and one of somebody else not at all, so a weak picture no longer spoils a
good set.

**Import** takes `.fsz` files, also those of roop-unleashed, and `.zip` files full of them. Old files get the better
method as soon as they are imported: Recast works the face out again from the pictures inside. An exported `.fsz` also
keeps the name and the tags.

### Backup

**Settings → Backup** puts face sets, presets, settings and projects into one `.recast` file, for safekeeping or for
another computer. When you bring one back, Recast first shows what is inside and what differs from here. You choose what
to take, and whether things that are already here stay, get replaced or are kept twice. Connected phones, their keys and
your results are not in the file.

### Phone videos

Phones do not take pictures at an even pace: 30 per second in daylight, 20 in the dark, with small pauses. The result
shows every frame for as long as the original did, so sound and picture stay together, and it keeps all sound tracks.

Many phones film in **HDR** (HLG, HDR10 and most Dolby Vision). Recast works in normal colours, and such a video used to
come out grey and flat. Now it makes a copy in normal colours while the file is added, and marks the file with **HDR**.
A minute of 4K at 30 pictures per second takes about a minute. The result is a normal video that looks the same on
every screen. Your original is not changed.

### Finding faces

A large face finder (SCRFD-34G) looks at the whole picture once, also for small, tilted and upside-down faces. Each find
is then turned upright, enlarged and checked by a second one, which also places the points for the swap. In our test
with 849 computer-made faces it found 88% instead of 82%, and of those between 36 and 90 pixels 94% instead of 58%,
without a single false find in 100 pictures without a face. Faces under 36 pixels are mostly too small for a swap.

### How a video is rendered

1. **Scan.** A face detector looks at a frame every quarter second (every third frame while nobody is there), and [TransNetV2](https://github.com/soCzech/TransNetV2) (MIT) finds where the shots begin. Stretches with nobody in them are written through as they are. Turn this off with **Skip stretches without a face**.
2. **Prepass.** Faces are found and followed a little ahead of the swap, so who a person is has been decided before their frames are swapped.
3. **Swap.**
4. **Finalize.** The finished video is checked (frame count, length, size, sound, last seconds decode) before it is saved. A video that fails is not handed out, and the job can be carried on.

The prepass overlaps with swapping. With **Skip stretches without a face** enabled, Recast first scans the whole video to plan which stretches can be copied; swapping starts after that scan. Skipping saves the most on videos with long stretches without a face, and saves no swap work where a face is in every frame. The time-left estimate covers swapping only; checking and saving the finished video follows. The shot model (31 MB) is downloaded the first time it is needed.

### Painted masks

**Paint** above the picture (key **B**) lets you decide by hand what gets swapped: **Keep original** for glasses, hair or
a hand, **New face** where the automatic mask went too far. The paint sticks to the face and follows it through the
video. When something changes, go to that frame and click **New mask from here**: each mask holds until the next one
starts. Save a project to keep the paint.

### Face swappers

| Model | Notes |
|---|---|
| HyperSwap Zero (default) | Recast's own blend of the three published HyperSwap models, made on your computer. Closer likeness and a cleaner picture than HyperSwap at the same speed, keeps the light of the scene |
| HyperSwap | HyperSwap 1a as published |
| AlphaFace | Strong likeness at 256 px, slower |
| InSwapper | Closest likeness to the source face |

### Masks

A mask keeps what is in front of the face: hands, hair, glasses, a cup.

| Mask | Notes |
|---|---|
| XSeg Zero (default) | Two published XSeg models that check each other, with a cleaner edge. Paints less over hands, hair and glasses than XSeg, and leaves less of the original face |
| XSeg | One of the two models inside XSeg Zero, a little quicker |
| CLIP | You describe in words what to keep |

### Models on this computer

**Settings → Models** lists every model with its size on the disk. Download one before you need it, watch or stop the
download, or delete a model you do not use. A deleted model is downloaded again when you choose it. The standard
models stay, because Recast needs them to start. **Clean up** removes files that are of no more use, such as
unfinished downloads. The models can only be changed on the computer, not from the phone.

### Try all models

**Try all** above the picture swaps the current frame with every face swapper and every enhancer, and shows the pictures
side by side with the time each one takes. Zoom in, drag to look around, click the best ones and choose **Use these**.
Models that are not on the computer yet are only downloaded when you ask for them there.

### Enhancers

| Enhancer | Notes |
|---|---|
| GPEN Zero (default) | GPEN 256 for small faces, GPEN 1024 for large ones. Adds only fine detail and keeps the likeness |
| GPEN 256 | Fastest, soft in close-ups |
| GPEN 512 | Crisp, stronger contrast |
| GPEN 1024 | Most skin detail, for close-ups |
| GFPGAN, CodeFormer, RestoreFormer++, DMDNet | Older ones, for badly damaged or blurry faces |

**Steady video** (in the **Enhance** tab, on by default) works with every enhancer and with none. Swaps and enhancers change skin
texture and light a little differently in every frame; this averages the change over time, following the motion of the
video, and lets go at a blink, an opening mouth or a cut. The face flickers less and loses a little fine detail.
The still preview cannot show it.

**Match the light** (in the **Enhance** tab, 70% by default) gives the new face the light and skin tone of the scene: dark
rooms, coloured lamps, light from one side. In black and white films and old photos the new face loses its colour too.
It costs next to no time and hardly changes the likeness; 0% turns it off.

Models that are not part of the default settings are downloaded when they are first used.

## TensorRT RTX engine

On first launch, Recast selects TensorRT RTX when its package is ready. The Windows release includes the package. Saved engine choices are kept, and you can choose CUDA under **Settings**, **Engine** at any time. Compatible ONNX models can use TensorRT RTX on supported NVIDIA RTX hardware; unsupported models keep using the base provider.

Development builds without the package can install it from **Settings**, **Engine**. The first TensorRT start takes longer because Recast prepares model engines for the card and writes them to its data cache.

Precision: **Mixed** (the default) uses half precision where the picture stays nearly the same, **FP32** keeps full precision, **FP16** uses half precision nearly everywhere.

Measured on an RTX 4070 with two faces at 720p and the standard settings: CUDA about 10 frames per second, TensorRT about 14, in Mixed and in FP32 alike. Other videos and cards differ. A model that TensorRT cannot run stays on CUDA.

## Use it from a program

Everything the page does goes through `http://127.0.0.1:8600/api`; the full list is at
[`/api/docs`](http://127.0.0.1:8600/api/docs) while Recast runs. Only programs on the same computer may use it.
A swap takes five steps: add a face, add a file, start a job, wait, fetch the result.

**curl**

```bash
curl -F "files=@face.jpg"  http://127.0.0.1:8600/api/sources      # -> [{"id": "SOURCE", ...}]
curl -F "files=@clip.mp4"  http://127.0.0.1:8600/api/targets      # -> [{"id": "TARGET", ...}]
curl -H "Content-Type: application/json" http://127.0.0.1:8600/api/jobs \
     -d '{"source_ids": ["SOURCE"], "targets": [{"target_id": "TARGET"}], "options": {"enhancer": "gpen_zero"}}'
curl http://127.0.0.1:8600/api/jobs/JOB                           # until "state" is "done"
curl -o result.mp4 http://127.0.0.1:8600/api/results/RESULT       # a name from "results", with %20 for spaces
```

**Python**

```python
import time
import httpx

with httpx.Client(base_url="http://127.0.0.1:8600/api", timeout=120) as api:
    source = api.post("/sources", files={"files": open("face.jpg", "rb")}).json()[0]
    target = api.post("/targets", files={"files": open("clip.mp4", "rb")}).json()[0]
    job = api.post("/jobs", json={"source_ids": [source["id"]], "targets": [{"target_id": target["id"]}]}).json()
    while job["state"] in ("queued", "running"):
        time.sleep(1)
        job = api.get(f"/jobs/{job['id']}").json()
    for name in job["results"]:
        open(name, "wb").write(api.get(f"/results/{name}").content)
```

**JavaScript** (Node)

```js
import { openAsBlob } from "node:fs";
import { writeFile } from "node:fs/promises";

const api = "http://127.0.0.1:8600/api";
const call = async (path, init) => (await fetch(api + path, init)).json();
const upload = async (path, file) => {
  const form = new FormData();
  form.append("files", await openAsBlob(file), file);
  return (await call(path, { method: "POST", body: form }))[0];
};
const source = await upload("/sources", "face.jpg"), target = await upload("/targets", "clip.mp4");
let job = await call("/jobs", {
  method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ source_ids: [source.id], targets: [{ target_id: target.id }] }),
});
while (["queued", "running"].includes(job.state)) {
  await new Promise((done) => setTimeout(done, 1000));
  job = await call(`/jobs/${job.id}`);
}
for (const name of job.results)
  await writeFile(name, Buffer.from(await (await fetch(`${api}/results/${encodeURIComponent(name)}`)).arrayBuffer()));
```

### Unfinished jobs

A stopped or failed job with a video has `can_resume` set, and `kept` says how many frames are safe. It stays in
`data/jobs` and in the list of jobs, also after a restart, until it is finished or deleted.

```bash
curl -X POST http://127.0.0.1:8600/api/jobs/JOB/cancel    # stop it
curl -X POST http://127.0.0.1:8600/api/jobs/JOB/resume    # carry on where it was
curl -X DELETE http://127.0.0.1:8600/api/jobs/JOB         # throw it away
```

`POST /api/preview` swaps one frame: the same `source_ids` and `options` as a job, with one `target_id` and a `frame`.
It answers with a JPEG. With `"measure": true` the header `X-Swap-Seconds` leaves out the time to load the models.

### Editor

Edits run in the background, one after another. Each finished edit is a new result, and the files it is made from never
change. `POST /api/results/{name}/use` puts a finished file back among the files to edit or swap.

```bash
curl -X POST http://127.0.0.1:8600/api/results/RESULT/use   # -> {"id": "TARGET", "name": "clip edited ....mp4", ...}
curl -F "files=@clip.mp4" http://127.0.0.1:8600/api/editor/sounds   # -> [{"id": "SOUND", "name": "clip.mp4", "duration": 4.0}]
curl -H "Content-Type: application/json" http://127.0.0.1:8600/api/edits \
     -d '{"parts": [{"target_id": "TARGET", "start": 0, "end": 90, "speed": 1, "volume": 1, "turn": 0, "mirror": false, "flip": false, "crop": null},
                    {"target_id": "TARGET2", "start": 30, "end": 120, "speed": 2, "volume": 0.5, "turn": 90, "mirror": true, "flip": false, "crop": [0.1, 0.1, 0.8, 0.8]}],
          "width": 640, "height": 360, "fit": "bars", "keep_sound": true,
          "music": {"sound_id": "SOUND", "volume": 0.5, "loop": true}, "format": "mp4", "quality": "high"}'
# -> {"id": "EDIT", "name": "clip", "state": "queued", "message": "Waiting", "progress": 0, "result": null, ...}
curl http://127.0.0.1:8600/api/edits                        # -> [{"id": "EDIT", "state": "done", "result": "clip edited ....mp4", ...}]
curl -X POST http://127.0.0.1:8600/api/edits/EDIT/cancel    # -> the edit; a queued or running one ends as "cancelled"
curl -H "Content-Type: application/json" http://127.0.0.1:8600/api/editor/frame \
     -d '{"part": {"target_id": "TARGET"}, "frame": 30, "to": "photo"}'   # -> {"result": "clip edited ....png"}
```

`to` says where the frame goes: `photo` for a result, `target` for a new file to swap, `face` for a face in the cast.

| Field | What it does |
|---|---|
| `parts` | One to 200 stretches of files, played in this order |
| `target_id` | The file a part comes from |
| `start`, `end` | Frame numbers from 0. `end` is not included; leave it out or `null` for the end of the file |
| `speed` | From 0.25 to 4 |
| `volume` | The loudness of the part's own sound, from 0 to 2 |
| `turn` | 0, 90, 180 or 270, clockwise |
| `mirror`, `flip` | Left and right, top and bottom |
| `crop` | Left, top, width and height as shares from 0 to 1 of the turned picture, or `null` |
| `width`, `height` | The size of the result: both or neither. Without them the first part decides |
| `fit` | `bars` adds black edges, `fill` cuts off what sticks out |
| `keep_sound` | Keep the sound of the videos |
| `music` | `sound_id`, `volume` and `loop` (start again until the video ends), or `null` |
| `format` | `mp4`, `webm` or `gif` for videos; `png`, `jpg` or `webp` for a photo, which is edited on its own |
| `quality` | `high`, `medium` or `small` |

While an edit runs, the event socket at `/api/events` tells its state and how far it is (`progress` from 0 to 1):

```json
{"type": "edit", "edit": {"id": "EDIT", "name": "clip", "state": "running", "message": "Making the video", "progress": 0.42, "result": null, "created": 1798453162.9}}
```

## What is where

| Folder | Contents |
|---|---|
| `app/roop` | The swap engine |
| `server` | The web server and its API |
| `web` | The page, made with React |
| `data` | Your results, unfinished videos, projects, face sets, settings and presets (not in git) |
| `app/models` | Downloaded models (not in git) |
| `pinokio.js`, `install.js`, `start.js`, `update.js`, `reset.js` | The Pinokio launcher |

**Tests:** `python -m unittest discover -s tests` in `app`, and `python -m unittest discover -s server/tests -t .` here.

## Licence

The code is under the [AGPL-3.0](app/LICENSE). The engine comes from
[roop-unleashed-wip](https://github.com/Adutchguy/roop-unleashed-wip), which builds on
[roop-unleashed](https://github.com/C0untFloyd/roop-unleashed). The swap models, the
face finders and GPEN are for non-commercial or research use only.
