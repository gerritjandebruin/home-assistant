"""Cijferrollen van een gasmeter lezen met de modellen van AI-on-the-edge-device.

Aangepaste Python-versie van delen van https://github.com/jomjol/AI-on-the-edge-device
(zie models/Licence-AI-on-the-edge.md). Voorbewerking en omrekening volgen de C++-code
(jomjol_tfliteclass/CTfLiteClass.cpp, jomjol_flowcontroll/ClassFlowCNNGeneral.cpp):

- ROI uitsnijden uit het rechtgezette beeld, schalen naar de modelinvoer (20x32, b x h),
  RGB, pixelwaarden als float 0-255 zonder normalisatie.
- 100 uitgangen (dig-class100, "Digit100"): argmax / 10 geeft de rolstand x.y.
- 10 uitgangen (dig-cont, "DoubleHyprid10"): argmax plus aandeel van de sterkste buur;
  fit = som van die twee, onder CNNGoodThreshold = afgewezen.
- Rollen combineren van rechts naar links met PointerEvalHybridNew.

Eigen toevoeging: zekerheid voor dig-class100 = softmax-kans binnen +/-0,3 rolstand
rond de winnaar (AI-on-the-edge kent voor dit modeltype geen drempel).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
import yaml
from ai_edge_litert.interpreter import Interpreter

from eigen import MIN_CERTAINTY, OwnModel

# code/include/defines.h
DIGIT_BAND = 3
DIGIT_TRANSITION_AREA_PREDECESSOR = 0.7
DIGIT_TRANSITION_AREA_FORWARD = 9.7

DECIMAL_AGREEMENT = 0.75  # aandeel van de verschoven lezingen dat het eens moet zijn (7 van 9)


@dataclass
class Roi:
    name: str
    x: int
    y: int
    w: int
    h: int
    read: bool = True  # False: rol is onleesbaar, cijfer komt uit de vorige stand
    shear: float = 0.0  # scheefstand van het cijfer in het vak (alleen decimalen)


@dataclass
class Config:
    angle: float
    center: tuple[float, float]
    digits: list[Roi]
    decimals: list[Roi] = field(default_factory=list)
    decimals_enabled: bool = False
    own_model: bool = False  # eigen model met automatische uitlijning in plaats van de vakken

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        d = yaml.safe_load(Path(path).read_text(encoding="utf-8"))

        def rois(key: str) -> list[Roi]:
            return [Roi(r["name"], *r["roi"], read=bool(r.get("read", True)),
                        shear=float(r.get("shear", 0.0))) for r in d.get(key) or []]

        return cls(
            angle=float(d["angle"]),
            center=tuple(d["center"]),
            digits=rois("digits"),
            decimals=rois("decimals"),
            decimals_enabled=bool(d.get("decimals_enabled", False)),
            own_model=bool(d.get("own_model", False)),
        )

    @property
    def active(self) -> list[Roi]:
        return self.digits + (self.decimals if self.decimals_enabled else [])


@dataclass
class RollResult:
    name: str
    value: float  # rolstand x.y; -1 als niet gelezen of afgewezen
    confidence: float
    reject: bool


class Model:
    def __init__(self, path: str | Path, min_confidence: float):
        self.it = Interpreter(model_path=str(path))
        self.it.allocate_tensors()
        self.inp = self.it.get_input_details()[0]
        self.out = self.it.get_output_details()[0]
        _, self.h, self.w, _ = (int(v) for v in self.inp["shape"])
        self.n_out = int(self.out["shape"][1])
        self.min_confidence = min_confidence
        if self.n_out not in (10, 100):
            raise ValueError(f"modeltype met {self.n_out} uitgangen wordt niet ondersteund")

    def predict(self, roi_rgb: np.ndarray) -> tuple[float, float]:
        img = cv2.resize(roi_rgb, (self.w, self.h), interpolation=cv2.INTER_AREA)
        self.it.set_tensor(self.inp["index"], img.astype(np.float32)[None, ...])
        self.it.invoke()
        o = self.it.get_tensor(self.out["index"])[0].astype(np.float64)
        if self.n_out == 100:
            k = int(np.argmax(o))
            p = np.exp(o - o.max())
            p /= p.sum()
            conf = float(sum(p[(k + d) % 100] for d in range(-3, 4)))
            return k / 10.0, conf
        num = int(np.argmax(o[:10]))
        plus, minus = (num + 1) % 10, (num - 1 + 10) % 10
        val, vplus, vminus = o[num], o[plus], o[minus]
        if vplus > vminus:
            result, fit = num + vplus / (vplus + val), val + vplus
        else:
            result, fit = num - vminus / (val + vminus), val + vminus
        return float(result) % 10.0, float(fit)


def straighten(img_bgr: np.ndarray, cfg: Config) -> np.ndarray:
    m = cv2.getRotationMatrix2D(cfg.center, cfg.angle, 1.0)
    return cv2.warpAffine(img_bgr, m, (img_bgr.shape[1], img_bgr.shape[0]), flags=cv2.INTER_LINEAR)


def crop(img: np.ndarray, r: Roi) -> np.ndarray:
    return img[r.y : r.y + r.h, r.x : r.x + r.w]


def decimal_input(rgb: np.ndarray, r: Roi, dx: int = 0, dy: int = 0) -> np.ndarray:
    """Uitsnede van een rode rol, bewerkt tot iets wat lijkt op de witte cijfers op zwart waarop het model
    getraind is: scheefstand eruit, alleen het groene kanaal (wit op rood) en het contrast opgerekt."""
    x, y = r.x + dx, r.y + dy
    m = np.float32([[1, r.shear, -x - r.shear * (y + r.h / 2)], [0, 1, -y]])
    g = cv2.warpAffine(rgb[..., 1], m, (r.w, r.h), flags=cv2.INTER_LINEAR).astype(np.float32)
    lo, hi = np.percentile(g, [5, 97])
    g = np.clip((g - lo) / max(hi - lo, 1.0) * 190 + 40, 0, 255).astype(np.uint8)
    return np.repeat(g[..., None], 3, axis=2)


def predict_roll(model: Model, rgb: np.ndarray, r: Roi, cfg: Config) -> tuple[float, float]:
    """Rolstand en zekerheid. Een decimaal wordt negen keer gelezen met het vak een paar pixels verschoven;
    de zekerheid is het aandeel lezingen dat het eens is. Zo valt een toevallig zeker lijkend fout cijfer af."""
    if not any(r is d for d in cfg.decimals):
        return model.predict(crop(rgb, r))
    got = [model.predict(decimal_input(rgb, r, dx, dy)) for dx in (-3, 0, 3) for dy in (-3, 0, 3)]
    vals = [v for v, c in got if c >= model.min_confidence]
    if not vals:
        return got[4]
    # middelste waarde op de cirkel 0-10: de lezing met de meeste andere binnen 0,5 rolstand
    near = [[(w - v + 5) % 10 - 5 for w in vals if abs((w - v + 5) % 10 - 5) <= 0.5] for v in vals]
    k = max(range(len(vals)), key=lambda n: (len(near[n]), -abs(sum(near[n]))))
    return round((vals[k] + float(np.median(near[k]))) % 10, 1) % 10, len(near[k]) / len(got)


def pointer_eval_hybrid(number: float, predecessor: float, eval_pred: int) -> int:
    """PointerEvalHybridNew zonder analoge voorganger."""
    after = int(math.floor(number * 10)) % 10
    before = (int(math.floor(number)) + 10) % 10
    if eval_pred < 0:
        return int(math.trunc(round(number * 100))) // 100  # 9,995 en hoger geeft 10 = ongeldig
    if DIGIT_TRANSITION_AREA_PREDECESSOR <= predecessor <= 10.0 - DIGIT_TRANSITION_AREA_PREDECESSOR:
        if after <= DIGIT_BAND or after >= 10 - DIGIT_BAND:
            return (int(round(number)) + 10) % 10
        return (int(math.trunc(number)) + 10) % 10
    if eval_pred <= 1:
        return (before + 1) % 10 if after > 5 else before % 10
    if DIGIT_TRANSITION_AREA_FORWARD >= predecessor or after >= 4:
        return before % 10
    return (before - 1 + 10) % 10


def combine(values: list[float]) -> str | None:
    """getReadout voor Digit100/DoubleHyprid10. None als een rol ontbreekt."""
    if not values or any(v < 0 or v >= 10 for v in values):
        return None
    prev = pointer_eval_hybrid(values[-1], -1, -1)
    if not 0 <= prev < 10:
        return None
    out = str(prev)
    for i in range(len(values) - 2, -1, -1):
        prev = pointer_eval_hybrid(values[i], values[i + 1], prev)
        out = str(prev) + out
    return out


@dataclass
class Reading:
    digits: str | None  # hele m³ uit de gelezen rollen (alleen read: true), None als onleesbaar
    rolls: list[RollResult]
    decimals: str = ""  # alleen de betrouwbare decimalen van voren af; "" als die er niet zijn


def read(img_bgr: np.ndarray, cfg: Config, model: Model, debug_dir: Path | None = None) -> Reading:
    st = straighten(img_bgr, cfg)
    rgb = cv2.cvtColor(st, cv2.COLOR_BGR2RGB)
    rolls: list[RollResult] = []
    for r in cfg.active:
        if not r.read:
            rolls.append(RollResult(r.name, -1.0, 0.0, False))
            continue
        v, conf = predict_roll(model, rgb, r, cfg)
        ok = conf >= (DECIMAL_AGREEMENT if any(r is d for d in cfg.decimals) else model.min_confidence)
        rolls.append(RollResult(r.name, v if ok else -1.0, conf, not ok))
    n = len(cfg.digits)
    whole = [res for r, res in zip(cfg.active[:n], rolls[:n]) if r.read]
    dec = rolls[n:]
    digits, decimals = None, ""
    if not any(res.reject for res in whole):
        # Een onzekere decimaal laat alleen zichzelf en de decimalen erachter vervallen, nooit de hele m³.
        good = next((k for k, res in enumerate(dec) if res.reject), len(dec))
        # Staat de laatste betrouwbare rol bijna op het volgende cijfer (3,9), dan bepaalt de rol erachter of het
        # 3 of 4 is. Is die onzeker, dan vervalt ook deze decimaal.
        while 0 < good < len(dec) and dec[good - 1].value % 1 >= 0.7:
            good -= 1
        for k in range(good, -1, -1):
            both = combine([res.value for res in whole + dec[:k]])
            if both:
                digits, decimals = both[: len(whole)], both[len(whole) :]
                break

    if debug_dir is not None:
        debug_dir.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(debug_dir / "frame.jpg"), img_bgr)
        ann = st.copy()
        for r, res in zip(cfg.active, rolls):
            col = (128, 128, 128) if not r.read else (0, 0, 255) if res.reject else (0, 255, 0)
            cv2.rectangle(ann, (r.x, r.y), (r.x + r.w, r.y + r.h), col, 2)
            label = "-" if not r.read else f"{res.value:.1f}"
            cv2.putText(ann, label, (r.x, r.y - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.8, col, 2)
            cv2.imwrite(str(debug_dir / f"{r.name}.png"), crop(st, r))
        cv2.imwrite(str(debug_dir / "rechtgezet.jpg"), ann)
    return Reading(digits, rolls, decimals)


def read_own(img_bgr: np.ndarray, cfg: Config, own: OwnModel, debug_dir: Path | None = None,
             light: float | None = None) -> Reading:
    """Lezen met het eigen model. Geen venster of een onzekere hele m³ geeft digits None (onleesbaar)."""
    if debug_dir is not None:
        debug_dir.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(debug_dir / "frame.jpg"), img_bgr)
    r = own.read(img_bgr, debug_dir, light)
    if r is None:
        return Reading(None, [RollResult(x.name, -1.0, 0.0, True) for x in cfg.active])
    rolls = [RollResult(x.name, *r.rolls[x.name], False) if x.name in r.rolls else RollResult(x.name, -1.0, 0.0, False)
             for x in cfg.active]
    if r.certainty < MIN_CERTAINTY:
        return Reading(None, rolls)
    liters = int(r.liters)
    return Reading(f"{liters // 1000:02d}", rolls, f"{liters % 1000:03d}"[: r.n_decimals])
