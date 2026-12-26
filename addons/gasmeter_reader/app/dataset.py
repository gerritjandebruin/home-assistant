"""Beelden bewaren om het model later bij te trainen. Staat los van het lezen zelf.

Per lezing hooguit een beeld van het scherpste frame plus een regel in automatisch.jsonl met wat het
model per rol ziet. Die labels zijn niet gecontroleerd; met het oog gelezen labels staan in labels.csv.

Van een goedgekeurde lezing blijft alleen het telwerk met een ruime rand over. Bij een onleesbare of afgekeurde
lezing, of als het telwerk niet te vinden is, blijft het hele beeld bewaard. De plek van de uitsnede staat in
automatisch.jsonl; load_sample zet hem terug op zijn plek.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from eigen import Crop, crop_box, find_window, uncrop
from reader import Config, Model, predict_roll, straighten

log = logging.getLogger("gasmeter")

MAX_SHIFT = 4.0  # pixels die een hoek van het telwerk op de uitsnede mag afwijken


def used_bytes(folder: Path) -> int:
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


def _encode(img) -> bytes:
    ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 95])
    if not ok:
        raise RuntimeError("beeld niet als jpg op te slaan")
    return jpg.tobytes()


def cut_out(frame) -> tuple[bytes, Crop] | None:
    """Het telwerk als jpg, of None als uitlijnen op de uitsnede niet hetzelfde venster geeft als op het hele beeld."""
    c = crop_box(frame)
    if c is None:
        return None
    jpg = _encode(frame[c.y : c.y + c.h, c.x : c.x + c.w])
    again = find_window(uncrop(cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR), c.x, c.y), c.light)
    whole = find_window(frame)
    if again is None or not np.array_equal(again[1], whole[1]) or np.abs(again[0] - whole[0]).max() > MAX_SHIFT:
        return None
    return jpg, c


def load_sample(path: Path, crops: dict[str, dict]):
    """Beeld op volle maat en de helderheid van de plaat (None bij een heel beeld). crops komt uit read_crops."""
    img = cv2.imread(str(path))
    c = crops.get(path.name)
    return (uncrop(img, c["x"], c["y"]), c["licht"]) if c else (img, None)


def read_crops(folder: Path) -> dict[str, dict]:
    f = folder / "automatisch.jsonl"
    if not f.exists():
        return {}
    rows = (json.loads(r) for r in f.read_text(encoding="utf-8").splitlines() if r.strip())
    return {r["bestand"]: r["uitsnede"] for r in rows if r.get("uitsnede")}


def save_sample(folder: Path, frame, cfg: Config, model: Model, now: datetime, max_mb: float, result: dict) -> Path | None:
    """Bewaart frame en modeluitkomst. Bij de limiet niets opslaan en ook niets verwijderen."""
    cut = cut_out(frame) if result.get("status") == "ok" else None
    jpg, crop = cut if cut else (_encode(frame), None)
    place = {"x": crop.x, "y": crop.y, "b": crop.w, "h": crop.h, "licht": crop.light} if crop else None

    rgb = cv2.cvtColor(straighten(frame, cfg), cv2.COLOR_BGR2RGB)
    rolls = []
    for r in cfg.digits + cfg.decimals:  # ook rollen die niet meetellen: juist die zijn nuttig om te trainen
        value, conf = predict_roll(model, rgb, r, cfg)
        rolls.append({"rol": r.name, "vak": [r.x, r.y, r.w, r.h], "gelezen": r.read, "scheefstand": r.shear,
                      "stand": round(value, 1), "zekerheid": round(conf, 2)})
    path = folder / f"{now:%Y%m%dT%H%M%SZ}.jpg"
    line = json.dumps({"tijd": now.isoformat(), "bestand": path.name, "bevestigd": False, "uitsnede": place,
                       "hoek": cfg.angle, "draaipunt": list(cfg.center), "rollen": rolls, **result}) + "\n"

    folder.mkdir(parents=True, exist_ok=True)
    used = used_bytes(folder)
    if used + len(jpg) + len(line) > max_mb * 1e6:
        log.warning("dataset: limiet van %s MB bereikt (%.1f MB in gebruik), beeld niet opgeslagen", max_mb, used / 1e6)
        return None
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_bytes(jpg)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    with (folder / "automatisch.jsonl").open("a", encoding="utf-8") as f:
        f.write(line)
    log.info("dataset: %s opgeslagen (%s, %d kB)", path.name, "telwerk" if crop else "heel beeld", len(jpg) // 1000)
    return path
