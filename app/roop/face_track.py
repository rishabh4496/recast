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
RECOG_EVERY = 6         # maximum frames between fresh ArcFace embeddings on a steady track
LAG = 12                # frames held back
BRIDGE = 3              # longest gap that is filled without seeing the face
MIN_FRAMES = 3          # a real face shows up at least this often within the lag
RESEARCH = 1.0          # share of the detection threshold when we know where to look (see any_angle.CONFIRM)
AHEAD_DRIFT = 0.12      # largest share of a face size a look-ahead guess may drift before re-measuring
MAX_UNSURE = 25         # frames in a row that only the less strict search may carry
SAME_PERSON = 0.75      # ArcFace cosine distance that rules out the same person
FRONTAL = 40            # degrees of yaw or pitch up to which identity can be trusted
WINDOWS = (2, 4, 7)     # half widths of the smoothing window


class _TrackPoints(np.ndarray):
    """Five points with a cache policy understood by face_util.measure_face."""

    def __new__(cls, points, cache):
        result = np.asarray(points).view(cls)
        result._track_cache = cache
        return result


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
    def __init__(self, number, acquired=None):
        self.number = number
        self.acquired = acquired
        self.ended = None       # frame at which a cut/reset closed this track
        self.faces = {}      # frame number -> face as measured
        self.poses = {}      # frame number -> pose
        self.seen = 0        # frames measured in total
        self.unsure = 0      # frames in a row with a poor score
        self.identity = None
        self.embedding = None
        self.normed_embedding = None
        self.last_recognition = None
        self.last_det_score = None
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
        recognition_skipped = bool(face.pop('_recognition_skipped', False))
        if embedding is not None and not recognition_skipped and turned_away(face) < FRONTAL:
            unit = embedding / max(np.linalg.norm(embedding), 1e-6)
            self.identity = unit if self.identity is None else self.identity * 0.9 + unit * 0.1
        if embedding is not None and not recognition_skipped:
            if self.last_recognition is None or index >= self.last_recognition:
                self.embedding = np.asarray(embedding).copy()
                normed = face.get('normed_embedding')
                self.normed_embedding = (np.asarray(normed).copy() if normed is not None
                                         else self.embedding / max(np.linalg.norm(self.embedding), 1e-6))
                self.last_recognition = index
        score = face.get('det_score')
        if score is not None and (self.last_det_score is None or index >= self.last):
            self.last_det_score = float(score)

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
        degree = 1 if len(t) == 2 else min(2 if two_sided else 1, max(0, len(t) - 2))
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
        self._explicit_cut = False
        self._shot_start = 0

    def look_ahead(self, index, picture, submit, ahead=None):
        """Start measuring known tracks for an upcoming frame ahead of `add`."""
        ahead = {} if ahead is None else ahead
        if self.research is None:
            return ahead
        for track in self.tracks:
            if (track.number not in ahead and (track.ended is None or index < track.ended)
                    and index - track.last <= self.lag and track.unsure < MAX_UNSURE):
                points = self._look_points(track, index, lookahead=True)
                ahead[track.number] = (points, submit(self.research, picture, points))
        return ahead

    def add(self, picture, faces, ahead=None, cut=False):
        """`faces` comes from a search of the whole picture, None if there was none."""
        index = self.count
        if cut or self._explicit_cut:
            self.reset()
            self._explicit_cut = False
        self.count += 1
        self.buffer.append((index, picture))
        alive = [t for t in self.tracks if (t.ended is None or index < t.ended)
                 and index - t.last <= self.lag and t.unsure < MAX_UNSURE]
        found = [(face, True) for face in faces or []]
        need = [track for track in alive if not self._already_found(track, index, found)]
        reused, fresh = {}, []
        for track in need:
            entry = ahead.get(track.number) if ahead else None
            if entry is not None:
                old_points, future = entry
                points = self._points(track, index)
                size = 112 * np.exp(track.predict(index)[3])
                cache = getattr(old_points, "_track_cache", None)
                skip_stale = cache is not None and (
                    not self._can_skip_recognition(track, index)
                    or cache.get("last_recognition") != track.last_recognition
                )
                if not skip_stale and np.hypot(*(points - old_points).T).max() <= AHEAD_DRIFT * size:
                    reused[track.number] = future
                    continue
                future.cancel()
            fresh.append(track)
        if ahead:
            used = set(reused)
            for number, (_, future) in ahead.items():
                if number not in used:
                    future.cancel()
        prepared = [self._look_points(track, index) for track in fresh]
        measured = iter(self.side_by_side(
            lambda pts: None if pts is None else self.research(picture, pts), prepared,
        ))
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

    def _look_points(self, track, index, *, lookahead=False):
        """Snapshot the crop points (and optional cached embedding) on the Tracker thread."""
        if self.research is None:
            return None
        points = self._points(track, index)
        if self._can_skip_recognition(track, index, lookahead=lookahead):
            points = _TrackPoints(points, {
                'embedding': track.embedding,
                'normed_embedding': track.normed_embedding,
                'det_score': track.last_det_score,
                'last_recognition': track.last_recognition,
            })
        return points

    def _look(self, track, index, picture):
        """The face where this track expects it."""
        points = self._look_points(track, index)
        return None if points is None else self.research(picture, points)

    def _can_skip_recognition(self, track, index, *, lookahead=False):
        if (track.embedding is None or track.normed_embedding is None
                or track.last_recognition is None or track.acquired is None):
            return False
        contiguous = (
            track.last == self.count - 1 and 1 <= index - track.last <= 3
            if lookahead else index - track.last == 1
        )
        if index - track.acquired <= 2 or not contiguous:
            return False                    # acquisition, recovery and backward research
        if index - track.last_recognition >= RECOG_EVERY or track.unsure:
            return False                    # periodic refresh or a weak tracking result
        if track.last_det_score is not None and track.last_det_score < self.threshold * 1.2:
            return False
        if self._nearby_track(track, index) or self._motion_changed(track, index):
            return False                    # crossing, sudden scale change or movement
        if self._turning(track):
            return False
        return True

    def _nearby_track(self, track, index):
        pose = track.predict(index)
        size = 112 * np.exp(pose[3])
        for other in self.tracks:
            if other is track or other.ended is not None or not other.poses:
                continue
            other_pose = other.predict(index)
            other_size = 112 * np.exp(other_pose[3])
            # Both boxes grow by 25%, plus extra uncertainty for occluded tracks.
            missed = max(0, index - other.last - 1)
            reach = 0.625 * (size + other_size) + 0.25 * missed * other_size
            if abs(pose[0] - other_pose[0]) < reach and abs(pose[1] - other_pose[1]) < reach:
                return True
        return False

    def _motion_changed(self, track, index):
        if not track.poses:
            return True
        latest = track.poses[track.last]
        predicted = track.predict(index)
        size = 112 * np.exp(latest[3])
        if np.hypot(*(predicted[:2] - latest[:2])) > 0.25 * size:
            return True
        ratio = np.exp(predicted[3] - latest[3])
        return abs(ratio ** 2 - 1) > 0.25

    @staticmethod
    def _turning(track):
        if not track.faces:
            return False
        indices = sorted(track.faces, reverse=True)[:2]
        turns = [turned_away(track.faces[i]) for i in indices]
        return turns[0] >= 18.0 or (len(turns) == 2 and abs(turns[0] - turns[1]) >= 10.0)

    def _occupied(self, face, index):
        """A second hit on a face that already has a track."""
        return any(_overlap(t.faces[index], face) for t in self.tracks if index in t.faces)

    def _new_track(self, face, index):
        self.born += 1
        track = Track(self.born, acquired=index)
        track.add(index, face, sure=True)
        self.tracks.append(track)
        # The face was probably there a little earlier, at an angle or size that
        # the normal search does not catch.
        for earlier, picture in reversed(list(self.buffer)[:-1]):
            if earlier < self._shot_start:
                break
            before = self._look(track, earlier, picture)
            if before is None or track.distance(before, earlier) is None or self._occupied(before, earlier):
                break
            track.add(earlier, before, self._sure(before))
        track.unsure = 0

    def skip(self, frames=1):
        """Frames pass that nobody looks at. Take everything `ready` first."""
        self.count += frames

    def reset(self):
        """Close active tracks at the current frame, for a shot boundary."""
        self._shot_start = self.count
        for track in self.tracks:
            if track.ended is None:
                track.ended = self.count

    def cut(self):
        """Mark the next frame as a new shot."""
        self._explicit_cut = True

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
