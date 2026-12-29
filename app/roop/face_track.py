"""Follow faces through a video so that a swap stays on its person.

Looking at every frame on its own makes a swap tremble, drop out at hard angles
and jump between people. The tracker holds back a few frames, which lets it

* connect the measurements of one person into a track, by position, size, turn
  and identity,
* look for a known face, less strictly, exactly where it must be. The slow
  search of the whole picture is only needed every few frames to find new
  faces, which are then followed backwards to where they first showed up,
* bridge the last short gaps from both sides,
* drop hits that never become a face for more than a moment,
* smooth position, turn and size with later frames too, so without lag.
"""
from collections import deque

import numpy as np
from scipy.optimize import linear_sum_assignment

from roop.any_angle import TEMPLATE, move, scale_of, similarity

SEARCH_EVERY = 4        # frames between searches of the whole picture
LAG = 12                # frames held back
BRIDGE = 3              # longest gap that is filled without seeing the face
MIN_FRAMES = 3          # a real face shows up at least this often within the lag
RESEARCH = 1.0          # share of the detection threshold when we know where to look (see any_angle.CONFIRM)
AHEAD_DRIFT = 0.12      # largest share of a face size a look-ahead guess may drift before re-measuring
MAX_UNSURE = 25         # frames in a row that only the less strict search may carry
SAME_PERSON = 0.75      # ArcFace cosine distance that rules out the same person
FRONTAL = 40            # degrees of yaw or pitch up to which identity can be trusted
WINDOWS = (2, 4, 7)     # half widths of the smoothing window


def _pose(face):
    """Position in the picture, turn, and log size of the ArcFace template."""
    matrix = similarity(face.kps, TEMPLATE)
    scale = scale_of(matrix)
    back = np.linalg.inv(np.vstack([matrix, [0, 0, 1]]))
    centre = back[:2] @ [56, 56, 1]
    return np.array([*centre, np.arctan2(back[1, 0], back[0, 0]), -np.log(scale)])


def _matrix(pose):
    """The inverse of _pose: frame -> 112 px template."""
    x, y, turn, size = pose
    c, s = np.cos(turn) * np.exp(-size), np.sin(turn) * np.exp(-size)
    m = np.array([[c, s], [-s, c]])
    return np.hstack([m, (56 - m @ [x, y])[:, None]])


def _near(turn, reference):
    """The same angle, expressed as close to `reference` as possible."""
    return turn + 2 * np.pi * np.round((reference - turn) / (2 * np.pi))


def _overlap(a, b):
    a, b = _pose(a), _pose(b)
    return np.hypot(*(a[:2] - b[:2])) < 50 * np.exp(min(a[3], b[3]))


def turned_away(face):
    pose = face.get('pose')
    return 0.0 if pose is None else float(max(abs(pose[0]), abs(pose[1])))


class Track:
    def __init__(self, number):
        self.number = number
        self.faces = {}      # frame number -> face as measured
        self.poses = {}      # frame number -> pose
        self.seen = 0        # frames measured in total
        self.unsure = 0      # frames in a row with a poor score
        self.identity = None
        self.choice = None   # what the caller decided about this person
        self.paint = None    # and which painted mask belongs to it

    @property
    def last(self):
        return max(self.poses)

    def add(self, index, face, sure):
        pose = _pose(face)
        if self.poses:
            near = min(self.poses, key=lambda i: abs(i - index))
            pose[2] = _near(pose[2], self.poses[near][2])
        self.faces[index], self.poses[index] = face, pose
        self.seen += 1
        self.unsure = 0 if sure else self.unsure + 1
        embedding = face.get('embedding')
        if embedding is not None and turned_away(face) < FRONTAL:
            unit = embedding / max(np.linalg.norm(embedding), 1e-6)
            self.identity = unit if self.identity is None else self.identity * 0.9 + unit * 0.1

    def predict(self, index):
        """Where the face should be, going on with half its recent speed."""
        known = sorted(self.poses, key=lambda i: abs(i - index))[:2]
        pose = self.poses[known[0]]
        if len(known) == 2 and abs(known[0] - known[1]) <= 3:
            step = (pose - self.poses[known[1]]) / (known[0] - known[1])
            pose = pose + step * np.clip(index - known[0], -3, 3) * 0.5
        return pose

    def distance(self, face, index):
        """0 = exactly where we expect this person, None = cannot be this person."""
        expected, pose = self.predict(index), _pose(face)
        size = 112 * np.exp(max(expected[3], pose[3]))
        missed = min(abs(index - i) for i in self.poses)
        shift = np.hypot(*(pose[:2] - expected[:2])) / size
        grow = abs(pose[3] - expected[3])
        if shift > 0.5 + 0.1 * missed or grow > 0.5 + 0.05 * missed:
            return None
        cost = shift + 0.5 * grow + 0.15 * abs(_near(pose[2], expected[2]) - expected[2])
        embedding = face.get('embedding')
        if self.identity is not None and embedding is not None and turned_away(face) < FRONTAL:
            apart = 1 - float(self.identity @ embedding) / max(
                np.linalg.norm(self.identity) * np.linalg.norm(embedding), 1e-6)
            if apart > SAME_PERSON + 0.15:
                return None
            cost += 0.5 * max(0.0, apart - 0.4)
        return cost


def smooth(times, poses, at):
    """Pose at `at` from the measurements around it.

    A parabola is fitted to the measurements in a window. The window grows as
    long as the parabola still explains them within their own noise, so a head
    that keeps still is held rock-steady and a quick turn is followed exactly.
    """
    times, poses = np.asarray(times, float), np.asarray(poses, float)
    size = np.exp(np.median(poses[np.abs(times - at) <= WINDOWS[-1], 3])) * 112 if len(times) else 1
    unit = np.array([size, size, 1.0, 1.0])
    floor = np.array([0.004, 0.004, 0.006, 0.006])   # measuring noise, in face sizes and radians
    best = None
    for half in WINDOWS:
        inside = np.abs(times - at) <= half
        t, p = times[inside] - at, poses[inside] / unit
        if best is not None and len(t) < 4:
            break
        two_sided = (t < 0).any() and (t > 0).any()
        degree = min(2 if two_sided else 1, max(0, len(t) - 2))
        weight = np.sqrt(np.clip(1 - (np.abs(t) / (half + 1)) ** 2, 0, None))
        basis = np.vander(t, degree + 1, increasing=True)
        fit = np.linalg.lstsq(basis * weight[:, None], p * weight[:, None], rcond=None)[0]
        spread = np.sqrt((((basis @ fit - p) * weight[:, None]) ** 2).sum(0) / max(1e-9, (weight ** 2).sum()))
        if best is None:
            best = fit[0].copy()
            continue
        good = spread < floor * 2
        best[good] = fit[0][good]
        if not good.any():
            break
    return best * unit


class Tracker:
    """Feed frames in order with `add`, take finished ones from `ready`."""

    def __init__(self, research=None, threshold=0.5, lag=LAG, side_by_side=map):
        self.research = research    # (frame, five points) -> face or None
        self.side_by_side = side_by_side    # like map, may look for several faces at once
        self.threshold = threshold  # detector score of an ordinary hit
        self.lag = lag
        self.buffer = deque()       # (frame number, picture)
        self.count = 0
        self.tracks = []
        self.born = 0

    def look_ahead(self, index, picture, submit, ahead=None):
        """Start measuring known tracks for an upcoming frame ahead of `add`."""
        ahead = {} if ahead is None else ahead
        if self.research is None:
            return ahead
        for track in self.tracks:
            if track.number not in ahead and index - track.last <= self.lag and track.unsure < MAX_UNSURE:
                points = self._points(track, index)
                ahead[track.number] = (points, submit(self.research, picture, points))
        return ahead

    def add(self, picture, faces, ahead=None):
        """`faces` comes from a search of the whole picture, None if there was none."""
        index = self.count
        self.count += 1
        self.buffer.append((index, picture))
        alive = [t for t in self.tracks if index - t.last <= self.lag and t.unsure < MAX_UNSURE]
        found = [(face, True) for face in faces or []]
        need = [track for track in alive if not self._already_found(track, index, found)]
        reused, fresh = {}, []
        for track in need:
            entry = ahead.get(track.number) if ahead else None
            if entry is not None:
                old_points, future = entry
                points = self._points(track, index)
                size = 112 * np.exp(track.predict(index)[3])
                if np.hypot(*(points - old_points).T).max() <= AHEAD_DRIFT * size:
                    reused[track.number] = future
                    continue
                future.cancel()
            fresh.append(track)
        if ahead:
            used = set(reused)
            for number, (_, future) in ahead.items():
                if number not in used:
                    future.cancel()
        measured = iter(self.side_by_side(lambda track: self._look(track, index, picture), fresh))
        for track in need:
            face = reused[track.number].result() if track.number in reused else next(measured)
            if face is not None and not any(_overlap(face, other) for other, _ in found):
                found.append((face, False))

        costs = np.full((len(alive), len(found)), 1e3)
        for i, track in enumerate(alive):
            for j, (face, _) in enumerate(found):
                cost = track.distance(face, index)
                if cost is not None:
                    costs[i, j] = cost
        for i, j in zip(*linear_sum_assignment(costs)):
            if costs[i, j] < 1e3:
                alive[i].add(index, found[j][0], self._sure(found[j][0]))
        for face, searched in found:
            if searched and not self._occupied(face, index):
                self._new_track(face, index)

    def _sure(self, face):
        return face.get('det_score', 1.0) >= self.threshold

    def _points(self, track, index):
        back = np.linalg.inv(np.vstack([_matrix(track.predict(index)), [0, 0, 1]]))[:2]
        return move(TEMPLATE, back)

    @staticmethod
    def _already_found(track, index, found):
        """True when a whole-frame search already returned a face right where this track expects it."""
        if not found:
            return False
        expected = track.predict(index)
        for other, _ in found:
            pose = _pose(other)
            if np.hypot(*(pose[:2] - expected[:2])) < 35 * np.exp(min(pose[3], expected[3])):
                return True
        return False

    def _look(self, track, index, picture):
        """The face where this track expects it."""
        if self.research is None:
            return None
        return self.research(picture, self._points(track, index))

    def _occupied(self, face, index):
        """A second hit on a face that already has a track."""
        return any(_overlap(t.faces[index], face) for t in self.tracks if index in t.faces)

    def _new_track(self, face, index):
        self.born += 1
        track = Track(self.born)
        track.add(index, face, sure=True)
        self.tracks.append(track)
        # The face was probably there a little earlier, at an angle or size that
        # the normal search does not catch.
        for earlier, picture in reversed(list(self.buffer)[:-1]):
            before = self._look(track, earlier, picture)
            if before is None or track.distance(before, earlier) is None or self._occupied(before, earlier):
                break
            track.add(earlier, before, self._sure(before))
        track.unsure = 0

    def skip(self, frames=1):
        """Frames pass that nobody looks at. Take everything `ready` first."""
        self.count += frames

    def ready(self, end=False):
        """[(picture, [(track, face), ...]), ...] that no later frame can change."""
        while self.buffer and (end or self.buffer[0][0] <= self.count - 1 - self.lag):
            index, picture = self.buffer.popleft()
            yield picture, [(track, face) for track in self.tracks if (face := self._finished(track, index)) is not None]
            keep = index - max(WINDOWS) - BRIDGE
            for track in self.tracks:
                for old in [i for i in track.poses if i < keep]:
                    del track.faces[old], track.poses[old]
            self.tracks = [t for t in self.tracks if t.poses]

    def _finished(self, track, index):
        times = sorted(track.poses)
        if track.seen < min(MIN_FRAMES, self.count):
            return None
        if index in track.faces:
            source = index
        else:
            before = max((i for i in times if i < index), default=None)
            after = min((i for i in times if i > index), default=None)
            if before is None or after is None or after - before > BRIDGE + 1:
                return None
            source = before if index - before <= after - index else after
        # Never smooth across a gap: the face may have moved anywhere meanwhile.
        run = [source]
        for step in (-1, 1):
            i = source
            while (following := next((i + step * k for k in range(1, BRIDGE + 2) if i + step * k in track.poses), None)) is not None:
                if abs(following - index) > max(WINDOWS):
                    break
                run.append(following)
                i = following
        run.sort()
        pose = smooth(run, [track.poses[i] for i in run], index)
        matrix = _matrix(pose)

        face = type(track.faces[source])(track.faces[source])
        back = np.linalg.inv(np.vstack([matrix, [0, 0, 1]]))[:2]
        face['align'] = matrix
        near = [track.faces[i].get('visible', 1.0) for i in run if abs(i - index) <= 1]
        face['visible'] = float(np.mean(near)) if near else 1.0
        face['kps'] = self._upright(track, run, index, 'kps', back)
        for name in ('landmark_2d_106', 'landmark_68'):
            if face.get(name) is not None:
                face[name] = self._upright(track, run, index, name, back)
        return face

    @staticmethod
    def _upright(track, run, index, name, back):
        """Landmarks averaged in the upright face, where only expressions move them."""
        total, weights = 0, 0
        for i in run:
            points = track.faces[i].get(name)
            if abs(i - index) <= 3 and points is not None:
                weight = 1 / (1 + (i - index) ** 2)
                total = total + weight * move(points, _matrix(track.poses[i]))
                weights += weight
        return move(total / weights, back).astype(np.float32)
