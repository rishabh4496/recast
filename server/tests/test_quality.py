"""Face set check: sharpness, light, size, views, likeness and copies, with made-up faces and drawn pictures."""
import tempfile
import time
import unittest
from types import SimpleNamespace

import cv2
import numpy as np
from fastapi.testclient import TestClient

from server.app import create_app
from server.quality import _light, angles, judge, view_of
from server.tests.test_api import LOCAL, FakeEngine


def head(yaw=0.0, pitch=0.0, roll=0.0, centre=(0.0, 0.0), unit=1.0):
    """Five points of a made-up head (eyes, nose tip, mouth corners) turned to the side by `yaw`
    (+ towards the picture's right), tilted down by `pitch` (+ looks down) and rolled by `roll` (+ right eye lower)."""
    x, y, z = np.array([[-3.2, 0, 0], [3.2, 0, 0], [0, 3.0, 4.5], [-2.2, 6.0, 1.5], [2.2, 6.0, 1.5]]).T  # z comes out of the picture
    yaw, pitch, roll = np.radians([yaw, pitch, roll])
    x, z = x * np.cos(yaw) + z * np.sin(yaw), -x * np.sin(yaw) + z * np.cos(yaw)
    y, z = y * np.cos(pitch) + z * np.sin(pitch), -y * np.sin(pitch) + z * np.cos(pitch)
    x, y = x * np.cos(roll) - y * np.sin(roll), x * np.sin(roll) + y * np.cos(roll)
    return np.stack([centre[0] + unit * x, centre[1] + unit * y], axis=1)


class AnglesTest(unittest.TestCase):
    def test_points_that_are_no_face(self):
        for points in (np.zeros((5, 2)), np.array([[0, 0], [10, 0], [5, 30], [0, 10], [10, 10.0]])):
            self.assertTrue(np.isfinite(angles(points)).all())

    def test_nose_towards_the_right_side_means_positive_yaw_and_right_view(self):
        points = head(yaw=30)
        self.assertGreater(points[2, 0], (points[0, 0] + points[1, 0]) / 2)  # the nose moves to the right of the picture
        yaw, pitch, _ = angles(points)
        self.assertAlmostEqual(yaw, 30, places=3)
        self.assertEqual(view_of(yaw, pitch), "right")

    def test_turned_to_the_left_side_is_negative_yaw_and_left_view(self):
        points = head(yaw=-35)
        self.assertLess(points[2, 0], (points[0, 0] + points[1, 0]) / 2)
        yaw, pitch, _ = angles(points)
        self.assertAlmostEqual(yaw, -35, places=3)
        self.assertEqual(view_of(yaw, pitch), "left")

    def test_looking_down_is_positive_pitch(self):
        for turn, view in ((35, "down"), (-35, "up"), (22, "front")):
            yaw, pitch, _ = angles(head(pitch=turn))
            self.assertAlmostEqual(pitch, turn, places=3)
            self.assertEqual(view_of(yaw, pitch), view)

    def test_a_tilted_or_upside_down_head_keeps_its_view(self):
        points = head(roll=20)
        yaw, pitch, roll = angles(points)
        self.assertAlmostEqual(roll, 20, places=3)
        self.assertEqual(view_of(yaw, pitch), "front")
        yaw, pitch, roll = angles(head(yaw=30, roll=170))
        self.assertAlmostEqual(roll, 170, places=3)
        self.assertEqual(view_of(yaw, pitch), "right")
        self.assertEqual(view_of(*angles(head(yaw=10))[:2]), "front")  # small turns are still front


class LimitsTest(unittest.TestCase):
    """Cases found with real pictures."""
    def picture(self, vector, yaw=0.0, **more):
        vector = np.array(vector, float)
        return {"sharp": 1.0, "light": 1.0, "light_parts": {"dark": 1.0, "burnt": 1.0, "uneven": 1.0}, "size": 1.0, "yaw": yaw, "pitch": 0.0,
                "roll": 0.0, "vector": vector / np.linalg.norm(vector), "hash": hash((*vector, yaw)) & (2 ** 64 - 1), **more}

    def notes(self, *pictures):
        return [(one["grade"], one["notes"]) for one in judge("x", list(enumerate(pictures)))["pictures"]]

    def test_dark_skin_in_good_light_is_not_a_dark_picture(self):
        face = np.full((256, 256), 55, np.uint8)
        face[100:112, 60:200] = 190     # light on the forehead, the eyes and the nose
        self.assertGreater(_light(face)["dark"], 0.9)
        self.assertLess(_light((face * 0.3).astype(np.uint8))["dark"], 0.1)

    def test_a_side_view_that_looks_less_alike_is_not_a_stranger(self):
        same = [self.picture((1, spread, 0)) for spread in (0, 0.5, -0.5)]
        self.assertEqual(self.notes(*same, self.picture((0.15, 0, 1), yaw=60))[3][0], "ok")
        self.assertEqual(self.notes(*same, self.picture((0.05, 0, 1)))[3], ("poor", ["May be another person"]))

    def test_of_two_people_nobody_is_the_stranger(self):
        self.assertEqual({grade for grade, _ in self.notes(self.picture((1, 0, 0)), self.picture((0, 1, 0)))}, {"ok"})

    def test_another_cut_of_the_same_photo_is_a_copy(self):
        notes = self.notes(self.picture((1, 0, 0)), self.picture((1, 0.1, 0), hash=0))
        self.assertEqual(notes[1], ("poor", ["Same as another picture"]))

    def test_light_from_one_side_never_costs_a_picture(self):
        light = {"dark": 1.0, "burnt": 1.0, "uneven": 0.0}
        self.assertEqual(self.notes(self.picture((1, 0, 0), light_parts=light)), [("ok", ["Light from one side"])])
        self.assertEqual(self.notes(self.picture((1, 0, 0), yaw=50, light_parts=light)), [("good", [])])


class CheckEngine(FakeEngine):
    """Made-up faces. Each picture carries its marks: who it shows and where the face looks, in the middle of the
    picture; which copy it is, in the top left corner. Made after the picture is drawn, so blurs do not hide them."""

    def __init__(self):
        super().__init__()
        self.hidden, self.during, self.calls = set(), None, 0

    def main_face(self, frame):
        with self._turn():
            self.calls += 1
            if self.during:
                self.during()
                self.during = None
            h, w = frame.shape[:2]
            identity, yaw, pitch = (int(v) for v in frame[h // 2, w // 2])
            variant = int(frame[0, 0, 0])
            if variant in self.hidden:
                return None
            side, cx, cy = min(h, w) / 2, w / 2, h / 2
            vector = embedding(identity, variant)
            return SimpleNamespace(bbox=np.array([cx - side / 2, cy - side / 2, cx + side / 2, cy + side / 2]),
                                   kps=head(yaw - 128, pitch - 128, 0, (cx, cy), unit=side / 16), det_score=0.9,
                                   normed_embedding=vector, embedding=vector)


def embedding(identity, variant):
    """One person's face, a little different in each copy. Two pictures of one person: about 0.73 alike; strangers: about 0."""
    base = np.random.default_rng(identity).normal(size=128)
    noise = np.random.default_rng(1000 + variant).normal(size=128)
    base, noise = base / np.linalg.norm(base), noise / np.linalg.norm(noise)
    vector = base + 0.6 * noise
    return vector / np.linalg.norm(vector)


def drawn_face(size):
    """A face-like drawing: skin, hair, eyes, nose, mouth and fine texture."""
    rng = np.random.default_rng(7)
    img = np.full((size, size, 3), 70, np.uint8)
    c = size // 2
    cv2.ellipse(img, (c, c), (int(size * .36), int(size * .46)), 0, 0, 360, (150, 170, 205), -1)
    cv2.ellipse(img, (c, int(size * .2)), (int(size * .42), int(size * .2)), 0, 180, 360, (30, 30, 40), -1)
    for x in (-0.16, 0.16):
        ex, ey = int(c + x * size), int(size * .42)
        cv2.ellipse(img, (ex, ey), (int(size * .09), int(size * .045)), 0, 0, 360, (245, 245, 245), -1)
        cv2.circle(img, (ex, ey), int(size * .035), (90, 60, 40), -1)
        cv2.circle(img, (ex, ey), int(size * .015), (10, 10, 10), -1)
    cv2.line(img, (c, int(size * .45)), (c - int(size * .03), int(size * .6)), (120, 130, 170), max(1, size // 200))
    cv2.ellipse(img, (c, int(size * .7)), (int(size * .12), int(size * .04)), 0, 0, 360, (80, 80, 150), -1)
    for _ in range(int(size * .8)):
        cv2.circle(img, (int(rng.integers(size)), int(rng.integers(size))), int(rng.integers(1, 3)),
                   tuple(int(v) for v in rng.integers(100, 200, 3)), -1)
    return img


def picture(identity=1, variant=1, yaw=0, pitch=0, side=600, blur=0.0, light=1.0, left_dark=False, grain=0):
    """A PNG of one drawn face, degraded as asked. `yaw` and `pitch` are where the face looks (degrees)."""
    img = drawn_face(side)
    if blur:
        img = cv2.GaussianBlur(img, (0, 0), blur)
    img = img.astype(np.float32) * light
    if left_dark:
        img[:, : side // 2] *= 0.4
    if grain:
        img += np.random.default_rng(variant).normal(0, grain, img.shape)
    img = np.clip(img, 0, 255).astype(np.uint8)
    img[side // 2 - 3: side // 2 + 3, side // 2 - 3: side // 2 + 3] = (identity, yaw + 128, pitch + 128)  # who, and where looking
    img[:2, :2] = (variant, 128, 128)  # which copy
    return cv2.imencode(".png", img)[1].tobytes()


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.engine = CheckEngine()
        self.client = TestClient(create_app(self.engine, self.dir.name), base_url=LOCAL)
        self.client.__enter__()
        while self.engine.state == "starting":
            time.sleep(0.01)

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.dir.cleanup()

    def make(self, *pictures):
        """A face set with these pictures. Returns (set id, [picture ids])."""
        key = self.client.post("/api/facesets", json={"name": "Me"}).json()["id"]
        files = [("files", (f"{i}.png", data)) for i, data in enumerate(pictures)]
        self.assertEqual(self.client.post(f"/api/facesets/{key}/pictures", files=files).status_code, 200)
        return key, [p["id"] for p in self.client.get("/api/facesets").json()[0]["pictures"]]

    def check(self, key):
        response = self.client.get(f"/api/facesets/{key}/check")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def grades(self, answer):
        return {p["id"]: p for p in answer["pictures"]}

    def test_five_clear_front_pictures_score_and_name_the_missing_views(self):
        key, ids = self.make(*(picture(variant=v, grain=3) for v in range(1, 6)))
        answer = self.check(key)
        self.assertEqual([p["grade"] for p in answer["pictures"]], ["good"] * 5)
        self.assertEqual(answer["views"], {"front": 5, "left": 0, "right": 0, "up": 0, "down": 0})
        self.assertEqual(answer["score"], 72)  # 0.45 for five clear, 0.4 for front only, 0.15 for all clear
        self.assertTrue(any("left" in a for a in answer["advice"]), answer["advice"])
        self.assertTrue(any("right" in a for a in answer["advice"]), answer["advice"])
        self.assertTrue(all(0 <= p["likeness"] <= 1 for p in answer["pictures"]))

    def test_blurred_dark_small_and_another_person_are_weak_with_plain_notes(self):
        key, ids = self.make(picture(variant=1), picture(variant=2), picture(variant=3), picture(variant=4, blur=4),
                             picture(variant=5, light=0.3), picture(variant=6, side=200), picture(identity=2, variant=7),
                             picture(variant=8, blur=4, grain=12))
        answer = self.check(key)["pictures"]
        notes = {p["id"]: (p["grade"], p["notes"]) for p in answer}
        self.assertEqual([notes[i][0] for i in ids[:3]], ["good"] * 3)
        share = [p["share"] for p in answer]     # how much each one counts for the new face
        self.assertAlmostEqual(sum(share), 1, delta=0.01)
        self.assertGreater(min(share[:3]), 1.5 * max(share[3], share[4], share[7]))
        self.assertLess(share[6], 0.01)
        for picture_id, grade, note in ((ids[3], "poor", "Blurry"), (ids[4], "poor", "Too dark"),
                                        (ids[5], "poor", "Face too small"), (ids[6], "poor", "May be another person"),
                                        (ids[7], "poor", "Blurry")):  # grain does not make a blurred face sharp
            self.assertEqual(notes[picture_id][0], grade)
            self.assertIn(note, notes[picture_id][1])

    def test_burnt_out_and_one_sided_light_are_noted(self):
        key, ids = self.make(picture(variant=1), picture(variant=2, light=2.6), picture(variant=3, left_dark=True))
        grades = self.grades(self.check(key))
        self.assertIn("Burnt out", grades[ids[1]]["notes"])
        self.assertEqual(grades[ids[1]]["grade"], "poor")
        self.assertIn("Light from one side", grades[ids[2]]["notes"])
        self.assertEqual(grades[ids[2]]["grade"], "ok")

    def test_copies_are_grouped_and_the_best_one_is_kept(self):
        key, ids = self.make(picture(variant=1), picture(variant=1, blur=1.0), picture(variant=1), picture(variant=2))
        grades = self.grades(self.check(key))
        self.assertIsNone(grades[ids[0]]["duplicate_of"])
        self.assertEqual(grades[ids[1]]["duplicate_of"], ids[0])
        self.assertEqual(grades[ids[2]]["duplicate_of"], ids[0])  # identical copy: the first one of the group is kept
        self.assertIn("Same as another picture", grades[ids[1]]["notes"])
        self.assertIsNone(grades[ids[3]]["duplicate_of"])  # the same person, another picture: not a copy

    def test_views_come_from_the_turn_of_the_face(self):
        key, ids = self.make(picture(variant=1, yaw=-35), picture(variant=2, yaw=35), picture(variant=3, pitch=30),
                             picture(variant=4), picture(variant=5))
        answer = self.check(key)
        self.assertEqual([p["view"] for p in answer["pictures"]], ["left", "right", "down", "front", "front"])
        self.assertEqual(answer["views"]["left"], 1)
        self.assertEqual(answer["views"]["right"], 1)
        self.assertFalse(any("left" in a or "right" in a for a in answer["advice"]), answer["advice"])

    def test_the_only_picture_of_a_view_is_kept_even_when_weak(self):
        key, ids = self.make(picture(variant=1, yaw=-35, blur=4), picture(variant=2), picture(variant=3), picture(variant=4),
                             picture(variant=5), picture(variant=6), picture(variant=7))
        answer = self.check(key)
        left = self.grades(answer)[ids[0]]
        self.assertEqual(left["view"], "left")
        self.assertEqual(left["grade"], "ok")
        self.assertIn("Only picture of this view, kept", left["notes"])
        self.assertEqual(answer["views"]["left"], 1)
        self.assertFalse(any(a.startswith("Remove") for a in answer["advice"]), answer["advice"])

    def test_removing_the_weak_pictures_never_makes_the_set_worse(self):
        key, ids = self.make(picture(variant=1), picture(variant=2), picture(variant=3), picture(variant=4, blur=4),
                             picture(variant=5, light=0.3), picture(identity=2, variant=6), picture(variant=7, yaw=-35, blur=4),
                             picture(variant=1, blur=1.0), picture(variant=8, yaw=30))
        before = self.check(key)
        for item in before["pictures"]:
            if item["grade"] == "poor":
                self.assertEqual(self.client.delete(f"/api/facesets/{key}/pictures/{item['id']}").status_code, 200)
        after = self.check(key)
        self.assertGreaterEqual(after["score"], before["score"])
        for view in before["views"]:
            self.assertGreaterEqual(after["views"][view], before["views"][view], view)

    def test_a_picture_without_a_face_is_poor_and_unknown(self):
        key, ids = self.make(picture(variant=1), picture(variant=2))
        self.engine.hidden = {2}
        answer = self.check(key)
        bad = self.grades(answer)[ids[1]]
        self.assertEqual((bad["grade"], bad["view"], bad["notes"]), ("poor", "unknown", ["No face found"]))
        self.assertEqual(answer["views"]["front"], 1)

    def test_the_second_check_and_one_more_picture_measure_only_what_is_new(self):
        key, ids = self.make(picture(variant=1), picture(variant=2), picture(variant=3))
        self.check(key)
        calls = self.engine.calls
        self.check(key)
        self.assertEqual(self.engine.calls, calls)
        before = self.engine.calls
        self.client.post(f"/api/facesets/{key}/pictures", files=[("files", ("4.png", picture(variant=4)))])
        self.assertEqual(self.check(key)["pictures"][-1]["id"], self.client.get("/api/facesets").json()[0]["pictures"][-1]["id"])
        self.assertEqual(self.engine.calls - before, 2)  # once when the picture is added, once when it is checked

    def test_an_unknown_set_is_404_and_an_engine_not_ready_is_503(self):
        response = self.client.get("/api/facesets/nothing-here/check")
        self.assertEqual((response.status_code, response.json()["detail"]), (404, "This face set does not exist any more"))
        key, ids = self.make(picture(variant=1))
        self.engine.state, self.engine.message = "starting", "Loading the engine"
        response = self.client.get(f"/api/facesets/{key}/check")
        self.assertEqual(response.status_code, 503)
        self.engine.state = "ready"

    def test_a_set_deleted_during_the_check_is_404_and_a_picture_deleted_is_left_out(self):
        key, ids = self.make(picture(variant=1), picture(variant=2), picture(variant=3))
        self.engine.during = lambda: self.client.delete(f"/api/facesets/{key}/pictures/{ids[1]}")
        answer = self.check(key)
        self.assertEqual([p["id"] for p in answer["pictures"]], [ids[0], ids[2]])
        self.client.post(f"/api/facesets/{key}/pictures", files=[("files", ("4.png", picture(variant=4)))])  # not checked yet
        self.engine.during = lambda: self.client.delete(f"/api/facesets/{key}")
        response = self.client.get(f"/api/facesets/{key}/check")
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
