"""Beelden bewaren om het model later bij te trainen. Staat los van het lezen zelf.

Per lezing hooguit een volledig frame (het scherpste) plus een regel in automatisch.jsonl met wat het
model per rol ziet. Die labels zijn niet gecontroleerd; met het oog gelezen labels staan in labels.csv.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

import cv2

from reader import Config, Model, predict_roll, straighten

log = logging.getLogger("gasmeter")


def used_bytes(folder: Path) -> int:
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


def save_sample(folder: Path, frame, cfg: Config, model: Model, now: datetime, max_mb: float, result: dict) -> Path | None:
    """Bewaart frame en modeluitkomst. Bij de limiet niets opslaan en ook niets verwijderen."""
    ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
    if not ok:
        raise RuntimeError("beeld niet als jpg op te slaan")

    rgb = cv2.cvtColor(straighten(frame, cfg), cv2.COLOR_BGR2RGB)
    rolls = []
    for r in cfg.digits + cfg.decimals:  # ook rollen die niet meetellen: juist die zijn nuttig om te trainen
        value, conf = predict_roll(model, rgb, r, cfg)
        rolls.append({"rol": r.name, "vak": [r.x, r.y, r.w, r.h], "gelezen": r.read, "scheefstand": r.shear,
                      "stand": round(value, 1), "zekerheid": round(conf, 2)})
    path = folder / f"{now:%Y%m%dT%H%M%SZ}.jpg"
    line = json.dumps({"tijd": now.isoformat(), "bestand": path.name, "bevestigd": False,
                       "hoek": cfg.angle, "draaipunt": list(cfg.center), "rollen": rolls, **result}) + "\n"

    folder.mkdir(parents=True, exist_ok=True)
    used = used_bytes(folder)
    if used + len(jpg) + len(line) > max_mb * 1e6:
        log.warning("dataset: limiet van %s MB bereikt (%.1f MB in gebruik), beeld niet opgeslagen", max_mb, used / 1e6)
        return None
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_bytes(jpg.tobytes())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    with (folder / "automatisch.jsonl").open("a", encoding="utf-8") as f:
        f.write(line)
    log.info("dataset: %s opgeslagen", path.name)
    return path
