"""Gasmeterlezer: op een MQTT-trigger een frame pakken, de rollen lezen, controleren en publiceren."""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import median_low

import cv2
import paho.mqtt.client as mqtt
import requests

from dataset import save_sample
from eigen import OwnModel
from reader import Config, Model, Reading, read, read_own

log = logging.getLogger("gasmeter")

OPTIONS = Path("/data/options.json")
STATE = Path("/data/state.json")
SHARE = Path("/share/gasmeter")
BUNDLED_ROIS = Path("/app/rois.yaml")
MODEL = Path("/app/models/dig-class100-0180-s2-q.tflite")
OWN_MODEL = Path("/app/models/eigen.npz")

MAX_SPREAD = 0.02  # m³; zoveel stroomt er hooguit door een G4 (6 m³/u) in de 12 s dat frames worden bewaard
HOLD_BELOW = 0.1  # m³; een kleinere daling is leesruis in decimaal 2 of 3, de vorige stand blijft dan staan

TOPIC_TRIGGER = "gasmeter/trigger"
TOPIC_AVAIL = "gasmeter/beschikbaar"
TOPIC_STAND = "gasmeter/stand"
TOPIC_RAW = "gasmeter/ruwe_lezing"
TOPIC_STATUS = "gasmeter/status"
TOPIC_LAST = "gasmeter/laatste_lezing"
TOPIC_ATTR = "gasmeter/attributen"

DEVICE = {
    "identifiers": ["gasmeter_reader"],
    "name": "Gasmeter",
    "manufacturer": "Schlumberger",
    "model": "G4 (uitgelezen met Shelly Camera)",
}


def load_options() -> dict:
    opts = json.loads(OPTIONS.read_text()) if OPTIONS.exists() else {}
    opts.setdefault("rtsp_url", "rtsp://192.168.1.142:554/stream/0")
    opts.setdefault("roi_file", "/homeassistant/addons/gasmeter_reader/rois.yaml")
    opts.setdefault("frames", 3)
    opts.setdefault("min_confidence", 0.4)
    opts.setdefault("max_m3_per_hour", 3.0)
    opts.setdefault("max_m3_per_dag", 20.0)
    opts.setdefault("startwaarde", 0)
    opts.setdefault("dataset_opslaan", False)
    opts.setdefault("dataset_max_mb", 500)
    return opts


def load_state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(state: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE)


def brightness(frame) -> tuple[float, float]:
    g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return float(g.mean()), float(g.std())


def usable(frame) -> bool:
    """Geen egaal zwart of wit beeld: dat geeft de camera vlak na het uitzetten van de privacymodus."""
    mean, std = brightness(frame)
    return std >= 15 and 10 < mean < 245


def open_stream(url: str, timeout: float = 30):
    # Na het uitzetten van de privacymodus duurt het ~10 s voordat de RTSP-server weer antwoordt.
    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|stimeout;10000000"
    start = time.monotonic()
    while True:
        cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
        if cap.isOpened():
            return cap
        cap.release()
        if time.monotonic() - start > timeout:
            raise RuntimeError(f"RTSP-stream niet te openen: {url}")
        time.sleep(1)


def grab_frames(url: str, n: int) -> list:
    """n frames, 1 s uit elkaar, pas als de belichting stabiel is.

    Direct na het openen komt eerst een zwart en dan een overbelicht wit beeld (de camera schakelt
    naar nachtzicht en de belichting moet nog bijregelen); pas na een paar seconden is het beeld bruikbaar.
    Daarom wachten tot twee bruikbare frames 1 s na elkaar ongeveer even helder zijn. Ook daarna zitten er
    nog wazige frames tussen (scherpte een vijfde van normaal), dus 12 s lang elke 0,5 s een frame
    bewaren en de n scherpste nemen.
    """
    cap = open_stream(url)
    candidates = []  # (scherpte, frame)
    try:
        start = time.monotonic()
        stable_ref = None  # (tijd, helderheid) van het eerste bruikbare frame
        sample_start = next_t = None
        while time.monotonic() - start < 45:
            ok, frame = cap.read()
            if not ok:
                continue
            now = time.monotonic()
            if sample_start is None:
                if not usable(frame):
                    stable_ref = None
                    continue
                mean = brightness(frame)[0]
                if stable_ref is None or abs(mean - stable_ref[1]) > 5:
                    stable_ref = (now, mean)
                    continue
                if now - stable_ref[0] < 1.0:
                    continue
                sample_start = next_t = now
            if now - sample_start > 12:
                break
            if now >= next_t:
                if usable(frame):
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    candidates.append((cv2.Laplacian(gray, cv2.CV_64F).var(), frame))
                next_t += 0.5
    finally:
        cap.release()
    if not candidates:
        raise RuntimeError("geen bruikbaar beeld binnen 45 s (zwart of overbelicht)")
    candidates.sort(key=lambda c: c[0], reverse=True)
    log.info("scherpte frames: %s", [round(c[0], 1) for c in candidates])
    return [f for _, f in candidates[:n]]


def vote(readings: list[Reading]) -> tuple[str | None, int, str]:
    """Hele m³ bij meerderheid, met het aantal stemmen, en daarbij zoveel decimalen als betrouwbaar zijn.

    Stroomt er gas, dan verschillen de frames een paar liter. De decimalen zijn daarom de mediaan van de
    frames die hooguit MAX_SPREAD uit elkaar liggen. Is dat geen meerderheid, dan vervalt een decimaal.
    """
    best, count = Counter(r.digits for r in readings).most_common(1)[0]
    if best is None:
        return None, count, ""
    same = [r.decimals for r in readings if r.digits == best]
    for k in range(max(map(len, same)), 0, -1):
        vals = [int(d[:k]) for d in same if len(d) >= k]
        mid = median_low(vals)
        close = [v for v in vals if abs(v - mid) <= max(MAX_SPREAD * 10**k, 1)]
        if len(close) > len(readings) // 2:
            return best, count, f"{median_low(close):0{k}d}"
    return best, count, ""


def compose(read_digits: str, decimals: str, cfg: Config, prev: float | None, startwaarde: float) -> float | None:
    """Volledige stand uit de gelezen rollen; rollen met read: false komen uit de vorige stand.

    Zijn er minder decimalen betrouwbaar dan de vorige keer en zijn de cijfers die er wel zijn gelijk, dan
    blijft de vorige stand staan, zodat de stand niet daalt. Ook een verschil naar beneden van minder dan
    HOLD_BELOW telt als leesruis in de laatste decimalen.
    """
    n_unread = sum(1 for r in cfg.digits if not r.read)
    if n_unread and any(r.read for r in cfg.digits[:n_unread]):
        raise ValueError("read: false mag alleen voor de voorste rollen")
    whole = int(read_digits)
    if n_unread:
        base_ref = prev if prev is not None else (startwaarde or None)
        if base_ref is None:
            return None
        unit = 10 ** len(read_digits)
        ref = math.floor(base_ref)
        whole += ref - ref % unit
        # Alleen als de gelezen rollen echt zijn overgerold (99 -> 00) gaan de voorste rollen een omhoog;
        # een kleine terugval blijft een terugval en wordt als "lager dan vorige" afgewezen.
        if ref - whole > unit // 2:
            whole += unit
    scale = 10 ** len(decimals)
    units = whole * scale + int(decimals or 0)
    stand = units / scale
    if prev is not None and stand < prev:
        if units == math.floor(round(prev * scale, 6)) or round(prev - stand, 6) < HOLD_BELOW:
            return prev
    return stand


def max_increase(hours: float, per_hour: float, per_day: float) -> float:
    """Grootste geloofwaardige stijging in m³: per uur, maar bij een langere pauze begrensd per dag.

    De ondergrens van 1 m³ is er omdat de vorige stand zonder decimalen gelezen kan zijn.
    """
    return 1.0 + min(per_hour * hours, per_day * max(hours / 24, 1.0))


class App:
    def __init__(self) -> None:
        self.opts = load_options()
        self.model = Model(MODEL, self.opts["min_confidence"])
        self.own = OwnModel(OWN_MODEL)
        self.state = load_state()
        self.lock = threading.Lock()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="gasmeter_reader")
        self.client.on_connect = self.on_connect
        self.client.on_message = self.on_message

    def roi_config(self) -> Config:
        p = Path(self.opts["roi_file"])
        return Config.load(p if p.exists() else BUNDLED_ROIS)

    # --- MQTT ---------------------------------------------------------------
    def connect(self) -> None:
        token = os.environ.get("SUPERVISOR_TOKEN")
        r = requests.get("http://supervisor/services/mqtt", headers={"Authorization": f"Bearer {token}"}, timeout=10)
        r.raise_for_status()
        svc = r.json()["data"]
        if svc.get("username"):
            self.client.username_pw_set(svc["username"], svc.get("password"))
        if svc.get("ssl"):
            self.client.tls_set()
        self.client.will_set(TOPIC_AVAIL, "offline", retain=True)
        self.client.connect(svc["host"], int(svc["port"]), keepalive=60)

    def on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        log.info("verbonden met MQTT (%s)", reason_code)
        self.publish_discovery()
        client.publish(TOPIC_AVAIL, "online", retain=True)
        client.subscribe(TOPIC_TRIGGER)

    def on_message(self, client, userdata, msg) -> None:
        if msg.topic == TOPIC_TRIGGER:
            threading.Thread(target=self.run_once, daemon=True).start()

    def publish_discovery(self) -> None:
        avail = {"availability_topic": TOPIC_AVAIL, "device": DEVICE}
        sensors = {
            "stand": {
                "name": "Stand",
                "state_topic": TOPIC_STAND,
                "unit_of_measurement": "m³",
                "device_class": "gas",
                "state_class": "total_increasing",
                "suggested_display_precision": 3,
                "json_attributes_topic": TOPIC_ATTR,
            },
            "ruwe_lezing": {"name": "Ruwe lezing", "state_topic": TOPIC_RAW, "icon": "mdi:counter",
                            "json_attributes_topic": TOPIC_ATTR},
            "status": {"name": "Status", "state_topic": TOPIC_STATUS, "icon": "mdi:check-decagram"},
            "laatste_lezing": {"name": "Laatste lezing", "state_topic": TOPIC_LAST, "device_class": "timestamp"},
        }
        for key, cfg in sensors.items():
            payload = {**cfg, **avail, "unique_id": f"gasmeter_reader_{key}",
                       "default_entity_id": f"sensor.gasmeter_{key}", "has_entity_name": True}
            self.client.publish(f"homeassistant/sensor/gasmeter_reader/{key}/config", json.dumps(payload), retain=True)

    # --- Lezen --------------------------------------------------------------
    def run_once(self) -> None:
        if not self.lock.acquire(blocking=False):
            log.info("lezing loopt al; trigger genegeerd")
            return
        try:
            self._run_once()
        except Exception as e:  # noqa: BLE001 - status naar HA, add-on blijft draaien
            log.exception("lezing mislukt")
            self.client.publish(TOPIC_STATUS, "onleesbaar", retain=True)
            self.client.publish(TOPIC_ATTR, json.dumps({"fout": str(e)}), retain=True)
        finally:
            self.lock.release()

    def _run_once(self) -> None:
        cfg = self.roi_config()
        frames = grab_frames(self.opts["rtsp_url"], int(self.opts["frames"]))
        tmp = SHARE / "_nieuw"
        shutil.rmtree(tmp, ignore_errors=True)
        readings: list[Reading] = []
        for i, f in enumerate(frames):
            debug = tmp if i == len(frames) - 1 else None
            readings.append(read_own(f, cfg, self.own, debug) if cfg.own_model else read(f, cfg, self.model, debug))
        shutil.rmtree(SHARE / "laatste", ignore_errors=True)
        tmp.rename(SHARE / "laatste")

        best, count, dec = vote(readings)
        n_dec = len(cfg.decimals) if cfg.decimals_enabled else 0
        prev = self.state.get("stand")
        prev_t = self.state.get("tijd")
        now = datetime.now(timezone.utc)
        n_unread = sum(1 for r in cfg.active if not r.read)
        raw = ("?" * n_unread + best + ("," + dec.ljust(n_dec, "?") if n_dec else "")) if best else "onleesbaar"
        attrs = {
            "rollen": [{"rol": x.name, "stand": round(x.value, 1), "zekerheid": round(x.confidence, 2)}
                       for x in readings[-1].rolls],
            "lezingen": [f"{r.digits},{r.decimals.ljust(n_dec, '?')}" if r.digits and n_dec else r.digits for r in readings],
            "betrouwbare_decimalen": len(dec),
            "vorige_stand": prev,
        }

        stand = None
        if best is None or count <= len(readings) // 2:
            status = "onleesbaar"
        else:
            stand = compose(best, dec, cfg, prev, float(self.opts["startwaarde"]))
            if stand is None:
                status = "onleesbaar"
                attrs["fout"] = "geen vorige stand of startwaarde voor de onleesbare voorste rol(len)"
            elif prev is not None and stand < prev:
                status = "lager dan vorige"
            elif prev is not None and prev_t is not None:
                hours = max((now - datetime.fromisoformat(prev_t)).total_seconds() / 3600, 0.0)
                if stand - prev > max_increase(hours, self.opts["max_m3_per_hour"], self.opts["max_m3_per_dag"]):
                    status = "te grote sprong"
                else:
                    status = "ok"
            else:
                status = "ok"

        attrs["berekende_stand"] = stand
        self.client.publish(TOPIC_RAW, raw, retain=True)
        self.client.publish(TOPIC_ATTR, json.dumps(attrs), retain=True)
        self.client.publish(TOPIC_STATUS, status, retain=True)
        if status == "ok":
            self.state = {"stand": stand, "tijd": now.isoformat()}
            save_state(self.state)
            self.client.publish(TOPIC_STAND, f"{stand:.3f}", retain=True)
            self.client.publish(TOPIC_LAST, now.isoformat(), retain=True)
        (SHARE / "laatste" / "lezing.json").write_text(
            json.dumps({"tijd": now.isoformat(), "ruw": raw, "status": status, **attrs}, indent=2))
        log.info("lezing %s, stand %s, status %s (frames %s)", raw, stand, status, attrs["lezingen"])
        self.save_dataset(frames[0], cfg, now, {"ruw": raw, "status": status, "berekende_stand": stand})

    def save_dataset(self, frame, cfg: Config, now: datetime, result: dict) -> None:
        if not self.opts["dataset_opslaan"]:
            return
        try:
            save_sample(SHARE / "dataset", frame, cfg, self.model, now, float(self.opts["dataset_max_mb"]), result)
        except Exception:  # noqa: BLE001 - de lezing is al gepubliceerd en mag hier niet op stuklopen
            log.exception("dataset: opslaan mislukt")

    def serve(self) -> None:
        SHARE.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                self.connect()
                break
            except Exception:  # noqa: BLE001
                log.exception("MQTT-verbinding mislukt, opnieuw over 30 s")
                time.sleep(30)
        self.client.loop_forever(retry_first_connection=False)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    App().serve()
