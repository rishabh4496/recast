"""Real swaps through the API. Needs the models and a GPU.

    python -m server.tests.real_swap SOURCE_PICTURE TARGET_PICTURE
"""
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np
from fastapi.testclient import TestClient

from server.app import create_app
from server.engine import Engine


def make_video(picture, path):
    """2 s: the face drifts, with 10 empty frames in the middle and a tone as sound."""
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-loop", "1", "-i", picture, "-f", "lavfi", "-i", "sine=440",
                    "-f", "lavfi", "-i", "color=gray:s=640x640:r=25", "-filter_complex",
                    "[0]scale=520:520[face];[2][face]overlay=x='10+n*2':y=60:enable='not(between(n,20,29))'[out]",
                    "-map", "[out]", "-map", "1:a", "-t", "2", "-r", "25", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    str(path)], check=True)


def probe(path):
    return json.loads(subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_entries",
                      "stream=codec_type,codec_name,width,height,nb_read_frames,duration", "-of", "json", str(path)],
                      capture_output=True, check=True).stdout)["streams"]


def main(source_picture, target_picture):
    engine = Engine()
    with tempfile.TemporaryDirectory() as folder:
        with TestClient(create_app(engine, folder), base_url="http://127.0.0.1:8600") as api:
            while engine.state == "starting":
                time.sleep(0.2)
            assert engine.state == "ready", engine.message
            print("engine", api.get("/api/status").json())

            def post(url, **kw):
                response = api.post(url, **kw)
                assert response.is_success, (url, response.status_code, response.text)
                return response

            last = None     # the latest job

            def add(kind, path):
                return post(f"/api/{kind}", files=[("files", (Path(path).name, Path(path).read_bytes()))]).json()[0]

            def run(name, target, cancel_at=None, expect="done", **request):
                job = post("/api/jobs", json={"source_ids": [source["id"]], "targets": [{"target_id": target["id"], **request.pop("trim", {})}],
                                              "options": request}).json()
                return finish(name, job, cancel_at, expect)

            def finish(name, job, cancel_at=None, expect="done"):
                nonlocal last
                while job["state"] in ("queued", "running"):
                    time.sleep(0.05)
                    job = api.get(f"/api/jobs/{job['id']}").json()
                    if cancel_at and job["done"] >= cancel_at:
                        api.post(f"/api/jobs/{job['id']}/cancel")
                last = job
                print(f"{name:<22}{job['state']}, {job['done']}/{job['total']} frames in {job['elapsed']}s, {job['message']}")
                assert job["state"] == expect, job
                return Path(folder, "output", job["results"][0]) if job["results"] else None

            def likeness(frame, person):
                faces = engine.detect(frame)
                assert len(faces) == 1, f"{len(faces)} faces in the result"
                return float(np.dot(faces[0].normed_embedding, person.normed_embedding))

            source = add("sources", source_picture)
            person = engine.detect(cv2.imread(source_picture))[0]
            photo = add("targets", target_picture)
            clip, phone = Path(folder, "clip.mp4"), Path(folder, "phone.mp4")
            make_video(target_picture, clip)
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-display_rotation", "90", "-i", str(clip),
                            "-c", "copy", str(phone)], check=True)
            uneven = Path(folder, "uneven.mp4")     # pictures 20 to 39 last twice as long
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(clip), "-vf", "setpts='(N+clip(N-20,0,20))/(25*TB)'",
                            "-fps_mode", "passthrough", "-c:v", "libx264", "-c:a", "copy", str(uneven)], check=True)
            slow = add("targets", uneven)
            video, rotated = add("targets", clip), add("targets", phone)

            for attempt in ("preview, first", "preview, again"):
                response = post("/api/preview", json={"source_ids": [source["id"]], "target_id": photo["id"]})
                print(f"{attempt:<22}{response.headers['x-swap-seconds']}s")
            assert likeness(cv2.imdecode(np.frombuffer(response.content, np.uint8), 1), person) > 0.6

            result = run("photo", photo)
            assert likeness(cv2.imread(str(result)), person) > 0.6

            def check_video(path, frames, codec):
                streams = {s["codec_type"]: s for s in probe(path)}
                assert int(streams["video"]["nb_read_frames"]) == frames, streams
                assert streams["video"]["codec_name"] == codec, streams
                assert abs(float(streams["audio"].get("duration", frames / 25)) - frames / 25) < 0.15, streams
                capture = cv2.VideoCapture(str(path))
                scores = [likeness(capture.read()[1], person) for _ in range(min(frames, 12))]
                capture.release()
                print(f"{'':<22}{streams['video']['width']}x{streams['video']['height']}, likeness {min(scores):.2f} to {max(scores):.2f}")
                assert min(scores) > 0.6

            check_video(run("video", video), 50, "h264")
            check_video(run("video, NVIDIA encoder", video, video_codec="h264_nvenc", trim={"start": 30, "end": 45}), 15, "h264")
            check_video(run("video, webm", video, video_format="webm", video_codec="libvpx-vp9", trim={"start": 0, "end": 12}), 12, "vp9")
            path = run("video, skip empty", video, no_face="skip", detection_threshold=0.5)
            streams = {s["codec_type"]: s for s in probe(path)}
            print(f"{'':<22}{streams['video']['nb_read_frames']} frames left, sound {streams['audio']['duration']}s")
            assert int(streams["video"]["nb_read_frames"]) == 40, streams
            check_video(run("phone video (rotated)", rotated, trim={"start": 0, "end": 12}), 12, "h264")
            assert run("stopped", video, cancel_at=5, expect="cancelled") is None
            assert last["can_resume"] and last["kept"] >= 4, last
            check_video(finish("carried on", post(f"/api/jobs/{last['id']}/resume").json()), 50, "h264")
            assert run("uneven, stopped", slow, cancel_at=25, expect="cancelled") is None
            path = finish("uneven, carried on", post(f"/api/jobs/{last['id']}/resume").json())
            shown = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "frame=pts_time", "-of", "csv=p=0", str(path)],
                                   capture_output=True, text=True, check=True).stdout.replace(",", " ").split()
            expected = [(n + min(max(n - 20, 0), 20)) / 25 for n in range(50)]
            assert len(shown) == 50 and all(abs(float(a) - b) < 0.003 for a, b in zip(shown, expected)), shown
            assert not list(Path(folder, "jobs").iterdir()), "job leftovers"
            run("photo after stopping", photo)
    print("OK")


if __name__ == "__main__":
    main(*sys.argv[1:])
