"""Eigen klein model voor deze gasmeter, met automatische uitlijning op de rand van het telwerk.

1. Het venster van het telwerk zoeken: de donkere strook waar de rode rollen in liggen. De randen geven
   verschuiving, draaiing en schaal; een verschoven camera is dus geen probleem.
2. Per rol een uitsnede van het rechtgezette venster (groen kanaal) naar 20x28 en door een klein netwerk
   (een verborgen laag, twee modellen gemiddeld): de kans per halve rolstand.
3. Alle rollen samen: een rol beweegt pas als de rol erachter van 9 naar 0 gaat. Van alle standen 00,000 tot
   99,999 wint de stand die het best bij de vijf rollen past.
Getraind op met het oog gelezen beelden van deze ene meter (models/eigen.npz).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

W, H, PAD = 800, 120, 8
ANGLES = (-11, -8, -14, -5, -17)  # grof recht; de rest volgt uit de randen
CENTER = {"dig4": 410, "dig5": 514, "dec1": 600, "dec2": 691, "dec3": 767}
MARGIN = 40
FLOOR = 5e-4  # kans die elke rolstand minstens houdt
MIN_CERTAINTY = 0.9

LITERS = np.arange(200000) / 2.0  # 0 tot 100 m³ in stappen van een halve liter


def _phases() -> list[np.ndarray]:
    low = LITERS % 10
    out = [low]
    for k in (10, 100, 1000, 10000):
        low = np.floor(LITERS / k) % 10 + np.clip(low - 9, 0, 1)
        out.append(low)
    return out[::-1]


PHASES = _phases()


@dataclass
class OwnReading:
    liters: float
    n_decimals: int
    certainty: float  # van de hele m³
    rolls: dict[str, tuple[float, float]]  # rolstand en zekerheid per rol


def _red_center(im: np.ndarray) -> tuple[float, float] | None:
    hsv = cv2.cvtColor(im, cv2.COLOR_BGR2HSV)
    red = ((hsv[..., 0] < 14) | (hsv[..., 0] > 174)) & (hsv[..., 1] > 150) & (hsv[..., 2] > 90)
    red = cv2.morphologyEx(red.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((9, 25), np.uint8))
    n, _, s, _ = cv2.connectedComponentsWithStats(red)
    c = [k for k in range(1, n) if s[k, 4] > 3000 and 2 < s[k, 2] / s[k, 3] < 8]
    if not c:
        return None
    k = max(c, key=lambda k: s[k, 4])
    return s[k, 0] + s[k, 2] / 2, s[k, 1] + s[k, 3] / 2


def _fit(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    if len(a) < 10:
        raise ValueError("rand te kort")
    k = np.abs(b - np.median(b)) <= 12
    a, b = a[k], b[k]
    if len(a) < 10 or len(a) < 0.5 * len(k):
        raise ValueError("rand te rommelig")
    p = np.polyfit(a, b, 1)
    for _ in range(4):
        r = np.abs(np.polyval(p, a) - b)
        ok = r <= max(1.5, np.median(r) * 2)
        p = np.polyfit(a[ok], b[ok], 1)
    return p


def find_window(img_bgr: np.ndarray, light: float | None = None) -> tuple[np.ndarray, np.ndarray] | None:
    """Hoekpunten (lb, rb, ro, lo) van het venster in het grof rechtgezette beeld, met die draaiing.

    light is de helderheid van de meterplaat; None meet hem uit het beeld. Een uitsnede mist de rest van de
    plaat en geeft daarom de waarde van het hele beeld mee.
    """
    for angle in ANGLES:
        rot = cv2.getRotationMatrix2D((850, 620), angle, 1)
        try:
            q = _corners(cv2.GaussianBlur(cv2.warpAffine(img_bgr, rot, (1920, 1080)), (5, 5), 0), light)
        except ValueError:
            continue
        # bij de goede draaiing loopt de bovenrand vrijwel recht
        if q is not None and abs(q[1][1] - q[0][1]) < 0.06 * abs(q[1][0] - q[0][0]):
            return q, rot
    return None


def plate_light(im: np.ndarray) -> float:
    return float(np.percentile(cv2.medianBlur(im[..., 0], 5)[400:760, 450:1350], 50))


@dataclass
class Crop:
    x: int
    y: int
    w: int
    h: int
    light: float


def crop_box(img_bgr: np.ndarray, margin: int = 80) -> Crop | None:
    """Vak om alle acht rollen met een ruime rand, in het oorspronkelijke beeld. None als het telwerk niet gevonden is."""
    found = find_window(img_bgr)
    if found is None:
        return None
    q, rot = found
    light = plate_light(cv2.GaussianBlur(cv2.warpAffine(img_bgr, rot, (1920, 1080)), (5, 5), 0))
    pts = cv2.transform(q[None], cv2.invertAffineTransform(rot))[0]
    h, w = img_bgr.shape[:2]
    x0, y0 = (max(int(v), 0) for v in pts.min(0) - margin)
    x1, y1 = min(int(pts[:, 0].max()) + margin, w), min(int(pts[:, 1].max()) + margin, h)
    return Crop(x0, y0, x1 - x0, y1 - y0, light)


def uncrop(crop_bgr: np.ndarray, x: int, y: int) -> np.ndarray:
    """De uitsnede terug op zijn plek in een egaal beeld van 1920x1080, zodat alle coordinaten blijven kloppen."""
    full = np.empty((1080, 1920, 3), np.uint8)
    full[:] = np.median(crop_bgr, axis=(0, 1)).astype(np.uint8)
    h, w = crop_bgr.shape[:2]
    full[y : y + h, x : x + w] = crop_bgr
    return full


def _corners(im: np.ndarray, light: float | None) -> np.ndarray | None:
    center = _red_center(im)
    if center is None:
        return None
    blue = cv2.medianBlur(im[..., 0], 5)
    m = (blue < (plate_light(im) if light is None else light) * 0.72).astype(np.uint8) * 255
    m[:, :350] = m[:, 1450:] = 0
    m[:380] = m[780:] = 0
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((15, 45), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((25, 25), np.uint8))
    n, lab, s, _ = cv2.connectedComponentsWithStats(m)
    cx, cy = center
    c = [k for k in range(1, n) if s[k, 2] > 450 and 30 < s[k, 3] < 160
         and s[k, 0] <= cx <= s[k, 0] + s[k, 2] and s[k, 1] <= cy <= s[k, 1] + s[k, 3]]
    if not c:
        return None
    k = max(c, key=lambda k: s[k, 4])
    q = (lab == k).astype(np.uint8)
    x, y, w, h = s[k, :4]
    xs = np.arange(x + 30, x + w - 60, 4)
    ys = np.arange(y + 15, y + h - 15)
    top = _fit(xs, np.argmax(q[:, xs], axis=0))
    bottom = _fit(xs, q.shape[0] - 1 - np.argmax(q[::-1][:, xs], axis=0))
    left = _fit(ys, np.argmax(q[ys], axis=1))
    right = _fit(ys, q.shape[1] - 1 - np.argmax(q[ys][:, ::-1], axis=1))

    def cross(p, v):
        yy = (p[0] * v[1] + p[1]) / (1 - p[0] * v[0])
        return v[0] * yy + v[1], yy

    tl, tr, bl = (np.float32(cross(*a)) for a in ((top, left), (top, right), (bottom, left)))
    scale = float(np.linalg.norm(tr - tl)) / 667
    if not 0.7 < scale < 1.4 or abs((bl - tl)[1] / scale - 54) > 14:
        return None
    # de schuine rechterkant is onderaan vaag: die hoek volgt uit de bovenrand, in de richting van die rand
    along = (tr - tl) / np.linalg.norm(tr - tl)
    down = np.float32([-along[1], along[0]])
    return np.float32([tl, tr, tr + scale * (-23.5 * along + 69.5 * down), bl])


def window(img_bgr: np.ndarray, light: float | None = None) -> np.ndarray | None:
    """Het telwerk recht en op vaste maat, of None als het niet te vinden is."""
    found = find_window(img_bgr, light)
    if found is None:
        return None
    q, rot = found
    a = cv2.getPerspectiveTransform(q, np.float32([[0, PAD], [W, PAD], [W, H - PAD], [0, H - PAD]]))
    return cv2.warpPerspective(img_bgr, a @ np.vstack([rot, [0, 0, 1]]), (W, H), flags=cv2.INTER_LINEAR)


class OwnModel:
    def __init__(self, path: str | Path):
        z = np.load(path)
        self.nets = [tuple(z[f"{n}{k}"] for n in ("w0_", "b0_", "w1_", "b1_"))
                     for k in range(sum(1 for f in z.files if f.startswith("w0_")))]

    def _predict(self, x: np.ndarray) -> np.ndarray:
        out = 0
        for w0, b0, w1, b1 in self.nets:
            o = np.maximum(x @ w0 + b0, 0) @ w1 + b1
            o = np.exp(o - o.max(1, keepdims=True))
            out = out + (o / o.sum(1, keepdims=True)).mean(0)
        return out / len(self.nets)

    def read(self, img_bgr: np.ndarray, debug: Path | None = None, light: float | None = None) -> OwnReading | None:
        win = window(img_bgr, light)
        if win is None:
            return None
        if debug is not None:
            cv2.imwrite(str(debug / "venster.png"), win)
        g = cv2.copyMakeBorder(win, 0, 0, MARGIN, MARGIN, cv2.BORDER_REPLICATE)[..., 1]
        g = cv2.GaussianBlur(g, (0, 0), 1.6).astype(np.float32)
        probs = {n: self._predict(np.array([_cell(g, cx + dx, dy) for dx in (-5, 0, 5) for dy in (-2, 2)]))
                 for n, cx in CENTER.items()}
        return _decode(probs)


def _cell(g: np.ndarray, cx: float, dy: float) -> np.ndarray:
    m = np.float32([[84 / 20, 0, cx + MARGIN - 42], [0, 4, dy]])
    c = cv2.warpAffine(g, m, (20, 30), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
    c = c[2:]
    lo, hi = np.percentile(c[3:-4], [5, 97])
    return np.clip((c - lo) / max(hi - lo, 12) * 2 - 1, -1.5, 1.5).ravel()


def _decode(probs: dict[str, np.ndarray]) -> OwnReading:
    s = np.zeros(len(LITERS))
    rolls = {}
    for (name, p), phase in zip(probs.items(), PHASES):
        k = int(p.argmax())
        near = p[[(k - 1) % 20, k, (k + 1) % 20]]
        rolls[name] = (float((k / 2 + (near[2] - near[0]) / 2 / near.sum()) % 10), float(near.sum()))
        p = p + FLOOR
        i = np.floor(phase * 2).astype(int) % 20
        f = phase * 2 - np.floor(phase * 2)
        s += np.log(p[i] * (1 - f) + p[(i + 1) % 20] * f)
    s = np.exp(s - s.max())
    s /= s.sum()
    best = float(LITERS[s.argmax()])
    dist = np.abs((LITERS - best + 50000) % 100000 - 50000)
    n = next((n for n, tol in ((3, 2), (2, 12), (1, 120)) if s[dist <= tol].sum() >= MIN_CERTAINTY), 0)
    whole = s[np.floor(LITERS / 1000) == np.floor(best / 1000)].sum()
    return OwnReading(best, n, float(max(whole, s[dist <= 12].sum())), rolls)
