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

# code/include/defines.h
DIGIT_BAND = 3
DIGIT_TRANSITION_AREA_PREDECESSOR = 0.7
DIGIT_TRANSITION_AREA_FORWARD = 9.7


@dataclass
class Roi:
    name: str
    x: int
    y: int
    w: int
    h: int
    read: bool = True  # False: rol is onleesbaar, cijfer komt uit de vorige stand


@dataclass
class Config:
    angle: float
    center: tuple[float, float]
    digits: list[Roi]
    decimals: list[Roi] = field(default_factory=list)
    decimals_enabled: bool = False

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        d = yaml.safe_load(Path(path).read_text(encoding="utf-8"))

        def rois(key: str) -> list[Roi]:
            return [Roi(r["name"], *r["roi"], read=bool(r.get("read", True))) for r in d.get(key) or []]

        return cls(
            angle=float(d["angle"]),
            center=tuple(d["center"]),
            digits=rois("digits"),
            decimals=rois("decimals"),
            decimals_enabled=bool(d.get("decimals_enabled", False)),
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


def model_input(rgb: np.ndarray, r: Roi, cfg: Config) -> np.ndarray:
    """Uitsnede voor het model. Decimalen: alleen het groene kanaal, want daarin is een wit cijfer op rood
    even contrastrijk als de witte cijfers op zwart waarop het model getraind is."""
    box = crop(rgb, r)
    if any(r is d for d in cfg.decimals):
        return np.repeat(box[..., 1:2], 3, axis=2)
    return box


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
    decimals: str | None = None  # None als de decimalen uit staan of onleesbaar zijn


def read(img_bgr: np.ndarray, cfg: Config, model: Model, debug_dir: Path | None = None) -> Reading:
    st = straighten(img_bgr, cfg)
    rgb = cv2.cvtColor(st, cv2.COLOR_BGR2RGB)
    rolls: list[RollResult] = []
    for r in cfg.active:
        if not r.read:
            rolls.append(RollResult(r.name, -1.0, 0.0, False))
            continue
        v, conf = model.predict(model_input(rgb, r, cfg))
        ok = conf >= model.min_confidence
        rolls.append(RollResult(r.name, v if ok else -1.0, conf, not ok))
    n = len(cfg.digits)
    whole = [res for r, res in zip(cfg.active[:n], rolls[:n]) if r.read]
    dec = rolls[n:]
    digits = decimals = None
    if not any(res.reject for res in whole):
        if dec and not any(res.reject for res in dec):
            both = combine([res.value for res in whole + dec])
            if both:
                digits, decimals = both[: len(whole)], both[len(whole) :]
        if digits is None:  # zonder (leesbare) decimalen tellen de hele m³ gewoon mee
            digits = combine([res.value for res in whole])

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
