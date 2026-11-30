"""Local prompted masks and conservative, explicitly recoverable optical tracking.

No model downloads or network calls. Masks refer to decoded source coordinates.
A loss is latched until a user keyframe; no automatic identity reassignment.
"""
from __future__ import annotations

import base64
import hashlib
import json
import tempfile
from pathlib import Path

import cv2
import numpy as np


def fingerprint(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def encode_mask(mask):
    okay, data = cv2.imencode('.png', np.where(mask > 0, 255, 0).astype('uint8'))
    if not okay:
        raise ValueError('Mask encoding failed')
    return base64.b64encode(data).decode('ascii')


def decode_mask(value, shape):
    raw = base64.b64decode(value, validate=True)
    if len(raw) > 20_000_000:
        raise ValueError('Mask is too large')
    mask = cv2.imdecode(np.frombuffer(raw, dtype='uint8'), cv2.IMREAD_GRAYSCALE)
    if mask is None or mask.shape != tuple(shape):
        raise ValueError('Mask dimensions do not match source')
    return np.where(mask >= 128, 255, 0).astype('uint8')


def segment(frame, box=None, strokes=(), prior=None):
    """Box + foreground/background click/brush constraints, including small parts.

    strokes: (x, y, radius, foreground). Foreground paint is a hard inclusion,
    background paint a hard exclusion. All coordinates are source pixels.
    """
    h, w = frame.shape[:2]
    labels = np.full((h, w), cv2.GC_BGD, np.uint8)
    if prior is not None and np.any(prior):
        region = cv2.dilate((prior > 0).astype('uint8'), np.ones((9, 9), np.uint8)) > 0
        labels[region] = cv2.GC_PR_BGD
        labels[prior > 0] = cv2.GC_PR_FGD
    elif box is not None:
        x0, y0, x1, y1 = map(int, box)
        x0, x1 = sorted((max(0, min(w - 1, x0)), max(0, min(w, x1))))
        y0, y1 = sorted((max(0, min(h - 1, y0)), max(0, min(h, y1))))
        if x1 - x0 < 2 or y1 - y0 < 2:
            raise ValueError('Draw a box at least 2 × 2 source pixels')
        labels[y0:y1, x0:x1] = cv2.GC_PR_FGD
    else:
        # Point-only prompting: local search around positive marks, not whole person.
        for x, y, radius, foreground in strokes:
            if foreground:
                cv2.circle(labels, (int(x), int(y)), max(12, int(radius) * 5), cv2.GC_PR_FGD, -1)
    for x, y, radius, foreground in strokes:
        cv2.circle(labels, (int(x), int(y)), max(1, int(radius)), cv2.GC_FGD if foreground else cv2.GC_BGD, -1)
    if not np.any((labels == cv2.GC_FGD) | (labels == cv2.GC_PR_FGD)):
        raise ValueError('Add foreground or draw a box first')
    if not np.any((labels == cv2.GC_BGD) | (labels == cv2.GC_PR_BGD)):
        raise ValueError('Mark some background outside the selection')
    cv2.setRNGSeed(721)
    cv2.grabCut(frame, labels, None, np.zeros((1, 65)), np.zeros((1, 65)), 3, cv2.GC_INIT_WITH_MASK)
    return np.where((labels == cv2.GC_FGD) | (labels == cv2.GC_PR_FGD), 255, 0).astype('uint8')


def advance(previous, current, mask):
    """Track only existing foreground, reject uncertain geometry/appearance.

    Returns (mask, confidence, reason). Empty output means loss, never a new ID.
    This is a conservative CPU baseline, not semantic segmentation of arbitrary fauna.
    """
    empty = np.zeros(mask.shape, np.uint8)
    if np.count_nonzero(mask) < 9:
        return empty, 0.0, 'empty selection'
    before = cv2.cvtColor(previous, cv2.COLOR_BGR2GRAY)
    after = cv2.cvtColor(current, cv2.COLOR_BGR2GRAY)
    points = cv2.goodFeaturesToTrack(before, maxCorners=160, qualityLevel=.005,
                                    minDistance=2, mask=mask, blockSize=3)
    if points is None or len(points) < 4:
        return empty, 0.0, 'too few features; add a correction keyframe'
    found, valid, errors = cv2.calcOpticalFlowPyrLK(before, after, points, None,
                                                    winSize=(31, 31), maxLevel=4)
    if found is None:
        return empty, 0.0, 'optical flow unavailable'
    back, backward_valid, _ = cv2.calcOpticalFlowPyrLK(after, before, found, None,
                                                      winSize=(31, 31), maxLevel=4)
    if back is None:
        return empty, 0.0, 'reverse flow unavailable'
    h, w = mask.shape
    coordinates = found.reshape(-1, 2)
    good = (valid.ravel() > 0) & (backward_valid.ravel() > 0)
    good &= np.linalg.norm(back - points, axis=2).ravel() < 1.5
    good &= errors.ravel() < 24
    good &= (coordinates[:, 0] >= 0) & (coordinates[:, 0] < w)
    good &= (coordinates[:, 1] >= 0) & (coordinates[:, 1] < h)
    confidence = float(np.mean(good))
    if np.count_nonzero(good) < 4 or confidence < .5:
        return empty, confidence, 'feature loss / occlusion / out of frame'
    transform, inliers = cv2.estimateAffinePartial2D(points[good], found[good],
                                                  method=cv2.RANSAC, ransacReprojThreshold=2)
    if transform is None or inliers.mean() < .65:
        return empty, confidence, 'inconsistent motion'
    scale = float(np.hypot(transform[0, 0], transform[0, 1]))
    if not .72 <= scale <= 1.38:
        return empty, confidence, 'implausible scale change'
    predicted = cv2.warpAffine(mask, transform, (w, h), flags=cv2.INTER_NEAREST)
    if np.count_nonzero(predicted) < np.count_nonzero(mask) * .55:
        return empty, confidence, 'selection left frame'
    # A separate pixel check stops stable LK features on changed/closed targets.
    aligned = cv2.warpAffine(previous, transform, (w, h))
    delta = np.abs(current.astype('float32') - aligned.astype('float32')).mean(axis=2)
    if float(np.mean(delta[predicted > 0])) > 38:
        return empty, confidence, 'appearance changed / possible blink or occlusion'
    # Only refine in the warped neighbourhood. Never search globally.
    try:
        refined = segment(current, prior=predicted)
        area = np.count_nonzero(refined)
        ratio = area / max(1, np.count_nonzero(predicted))
        overlap = np.count_nonzero((refined > 0) & (predicted > 0)) / max(1, area)
        if .55 <= ratio <= 1.7 and overlap >= .6:
            predicted = refined
        elif ratio < .55:
            return empty, confidence, 'foreground vanished / possible blink'
    except cv2.error:
        pass
    return predicted, confidence, 'tracked'


class CutoutSession:
    def __init__(self, source, state=None):
        self.source = str(Path(source).resolve())
        capture = cv2.VideoCapture(self.source)
        try:
            if not capture.isOpened():
                raise ValueError('Cannot open source video')
            self.count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
            self.shape = (int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)), int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)))
            self.fps = float(capture.get(cv2.CAP_PROP_FPS)) or 25.0
        finally:
            capture.release()
        if self.count < 1:
            raise ValueError('Source has no readable frames')
        self.identity = fingerprint(self.source)
        self.keys = {}
        self.status = {}
        if state and (state.get('source_sha256') != self.identity or tuple(state.get('shape', ())) != self.shape):
            raise ValueError('Saved masks belong to another video; reselect the target')
        self._cache = tempfile.TemporaryDirectory(prefix='dreammachine-cutout-')
        if state:
            if state.get('source_sha256') != self.identity or tuple(state.get('shape', ())) != self.shape:
                raise ValueError('Saved masks belong to another video; reselect the target')
            for index, value in state.get('keys', {}).items():
                self.set_key(int(index), decode_mask(value, self.shape))

    def frame(self, index):
        capture = cv2.VideoCapture(self.source)
        try:
            capture.set(cv2.CAP_PROP_POS_FRAMES, int(index))
            okay, frame = capture.read()
            if not okay:
                raise ValueError(f'Cannot decode frame {index}')
            return frame
        finally:
            capture.release()

    def state(self):
        return {'version': 1, 'source_sha256': self.identity, 'shape': list(self.shape),
                'keys': {str(k): encode_mask(v) for k, v in sorted(self.keys.items())}}

    def _path(self, index):
        return Path(self._cache.name) / f'{int(index):09d}.png'

    def set_key(self, index, mask):
        if not 0 <= index < self.count or mask.shape != self.shape:
            raise ValueError('Keyframe outside source or wrong dimensions')
        self.keys[int(index)] = np.where(mask > 0, 255, 0).astype('uint8')
        self.status.clear()
        for path in Path(self._cache.name).glob('*.png'):
            path.unlink()

    def delete_key(self, index):
        if index in self.keys:
            del self.keys[index]
            self.status.clear()
            for path in Path(self._cache.name).glob('*.png'):
                path.unlink()

    def mask(self, index):
        if index in self.keys:
            return self.keys[index].copy()
        if index not in self.status:
            raise ValueError('Masks are not prepared. Use Track clip after every correction')
        result = cv2.imread(str(self._path(index)), cv2.IMREAD_GRAYSCALE)
        if result is None:
            raise ValueError(f'Mask cache missing at frame {index}; track again')
        return result

    def propagate(self, progress=None, cancelled=lambda: False):
        if not self.keys:
            raise ValueError('Save at least one selection keyframe')
        if fingerprint(self.source) != self.identity:
            raise ValueError('Source video changed; reload it')
        self.status.clear()
        keys = sorted(self.keys)
        ranges = [(keys[0], range(keys[0] - 1, -1, -1))]
        ranges += [(key, range(key + 1, keys[pos + 1] if pos + 1 < len(keys) else self.count))
                   for pos, key in enumerate(keys)]
        for key in keys:
            self.status[key] = {'state': 'keyframe', 'confidence': 1., 'reason': 'manual selection'}
        done = len(keys)
        for start, indices in ranges:
            previous, mask, lost = self.frame(start), self.keys[start].copy(), False
            for index in indices:
                if cancelled():
                    self.status.clear()
                    raise InterruptedError('Tracking cancelled; cached masks are incomplete')
                current = self.frame(index)
                if lost:
                    mask = np.zeros(self.shape, np.uint8)
                    confidence, reason = 0., 'loss latched; add a manual correction keyframe'
                else:
                    mask, confidence, reason = advance(previous, current, mask)
                    lost = not np.any(mask)
                if not cv2.imwrite(str(self._path(index)), mask):
                    self.status.clear()
                    raise OSError('Cannot save mask cache')
                self.status[index] = {'state': 'lost' if lost else 'tracked',
                                      'confidence': confidence, 'reason': reason}
                previous = current
                done += 1
                if progress:
                    progress(done, self.count)
        return dict(self.status)

    def close(self):
        self._cache.cleanup()


def export_rgba(session, destination, *, start=0, reverse=False, mirror=False,
                flip=False, rotate=False, cancelled=lambda: False, progress=None):
    """Lossless transparent PNG sequence of original source pixels + tracking log.

    Existing video codecs (MP4/AVI) cannot carry this alpha. Output is new-only;
    a failed/cancelled output keeps INCOMPLETE and must never be labelled saved.
    """
    if len(session.status) != session.count:
        raise ValueError('Track the complete clip before exporting')
    if fingerprint(session.source) != session.identity:
        raise ValueError('Source video changed; reload it')
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    marker = destination / 'INCOMPLETE'
    marker.write_text('Export incomplete. Do not use as a completed sequence.\n')
    indices = range(session.count - 1, start - 1, -1) if reverse else range(start, session.count)
    total = len(indices)
    for number, index in enumerate(indices):
        if cancelled():
            raise InterruptedError('Export cancelled; incomplete sequence retained')
        frame, mask = session.frame(index), session.mask(index)
        rgba = cv2.cvtColor(frame, cv2.COLOR_BGR2BGRA)
        rgba[:, :, 3] = mask
        rgba[mask == 0, :3] = 0
        if mirror:
            rgba = cv2.flip(rgba, 1)
        if flip:
            rgba = cv2.flip(rgba, 0)
        if rotate:
            rgba = cv2.rotate(rgba, cv2.ROTATE_90_CLOCKWISE)
        if not cv2.imwrite(str(destination / f'frame{number:06d}.png'), rgba):
            raise OSError('PNG write failed')
        if progress:
            progress(number + 1, total)
    (destination / 'tracking.json').write_text(json.dumps({'fps': session.fps, 'source_sha256': session.identity,
        'start': start, 'reverse': reverse, 'frames': session.status}, indent=2))
    marker.unlink()
    return str(destination)
