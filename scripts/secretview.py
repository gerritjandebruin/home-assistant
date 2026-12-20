"""Leest open Secret View-opdrachten rond Utrecht en de route naar Alkmaar/Petten en schrijft
ze naar /config/.secretview.json (gelezen door sensor.secret_view_opdrachten).

Gebruikt de interne API van platform.secretview.io; die is niet officieel en kan zonder
waarschuwing veranderen. Inloggen gaat via Clerk: de cookie `__client` van clerk.secretview.io
staat als `secretview_client` in /config/secrets.yaml. Daarmee haalt het script telkens een
sessiesleutel van een minuut op. De sessie verloopt drie maanden na het inloggen in de browser;
log dan opnieuw in en zet de nieuwe cookie in secrets.yaml.
"""
import json, os, sys, time
import requests
import yaml

CLERK = "https://clerk.secretview.io/v1"
API = "https://api.mysteryshopping.secretview.io"
ORIGIN = "https://platform.secretview.io"
UIT = "/config/.secretview.json"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
# Zoekpunten: (naam, lat, lon, straal in km). Samen Utrecht en de route naar Alkmaar en Petten.
PUNTEN = [
    ("Utrecht", 52.0907, 5.1214, 12),
    ("Breukelen", 52.1720, 5.0010, 8),
    ("Amsterdam", 52.3676, 4.9041, 12),
    ("Zaandam", 52.4420, 4.8292, 8),
    ("Castricum", 52.5480, 4.6690, 10),
    ("Alkmaar", 52.6324, 4.7534, 10),
    ("Petten", 52.7660, 4.6610, 8),
]


def kies(d, *namen):
    """Eerste niet-lege waarde van een (geneste, met punten) sleutel."""
    for n in namen:
        v = d
        for k in n.split("."):
            v = v.get(k) if isinstance(v, dict) else None
        if v not in (None, "", []):
            return v
    return None


def sessiesleutel(s):
    h = {"Origin": ORIGIN, "User-Agent": UA, "Cookie": "__client=" + s["secretview_client"]}
    r = requests.get(CLERK + "/client", headers=h, timeout=15)
    r.raise_for_status()
    c = r.json().get("response") or {}
    sid = c.get("last_active_session_id") or next((x["id"] for x in c.get("sessions", []) if x.get("status") == "active"), None)
    if not sid:
        raise SystemExit("geen actieve Secret View-sessie: opnieuw inloggen en secretview_client vervangen")
    r = requests.post(f"{CLERK}/client/sessions/{sid}/tokens", headers=h, timeout=15)
    r.raise_for_status()
    return r.json()["jwt"]


def lijst(j):
    if isinstance(j, list):
        return j
    for k in ("data", "items", "results", "assignments", "openAssignments"):
        v = j.get(k) if isinstance(j, dict) else None
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            w = lijst(v)
            if w:
                return w
    return []


def main():
    with open("/config/secrets.yaml") as f:
        s = yaml.safe_load(f)
    h = {"Authorization": "Bearer " + sessiesleutel(s), "Accept": "application/json", "Content-Type": "application/json",
         "X-Api-Version": "1.5", "X-Localize-Server-Side": "nl", "Origin": ORIGIN, "User-Agent": UA}
    gezien, uit, velden = set(), [], None
    for naam, lat, lon, km in PUNTEN:
        body = {"gps": {"latitude": lat, "longitude": lon, "minRadius": 0, "maxRadius": km}, "filter": {}}
        r = requests.post(API + "/openassignments/gps", json=body, headers=h, timeout=30)
        if not r.ok:
            raise SystemExit(f"API gaf {r.status_code} bij {naam}: {r.text[:200]}")
        for o in lijst(r.json()):
            if not isinstance(o, dict):
                continue
            velden = velden or sorted(o.keys())
            loc = kies(o, "locationId", "location.id") or ""
            vt = kies(o, "visitTypeId", "visitType.id") or ""
            sleutel = f"{loc}-{vt}" if loc or vt else json.dumps(o, sort_keys=True)[:80]
            if sleutel in gezien:
                continue
            gezien.add(sleutel)
            cats = o.get("assignmentCategories") or []
            soort = ", ".join(str(c.get("name") or c.get("title") or "") if isinstance(c, dict) else str(c) for c in cats).strip(", ")
            uit.append({
                "id": sleutel,
                "titel": kies(o, "visitTypeAdvertorialName", "visitTypeName", "title", "name"),
                "locatie": kies(o, "locationName", "location.name"),
                "plaats": kies(o, "locationCity", "city", "location.city"),
                "merk": kies(o, "retailFormulaName", "retailFormula.name"),
                "soort": soort or None,
                "vergoeding": kies(o, "advance", "reward", "budget"),
                "van": kies(o, "begin", "from", "startDate"),
                "tot": kies(o, "end", "until", "endDate"),
                "webshop": o.get("isWebshop"),
                "url": f"{ORIGIN}/explore/locations/{loc}/visit-type/{vt}" if loc and vt else ORIGIN,
            })
    tmp = UIT + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"tijd": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "aantal": len(uit), "velden": velden or [],
                   "opdrachten": uit[:80]}, f, ensure_ascii=False)
    os.replace(tmp, UIT)
    print(f"{len(uit)} opdrachten")


if __name__ == "__main__":
    try:
        main()
    except SystemExit as e:
        with open(UIT, "w") as f:
            json.dump({"tijd": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "fout": str(e), "aantal": 0, "opdrachten": []}, f)
        sys.exit(1)
    except Exception as e:  # netwerk, JSON, verlopen sessie
        with open(UIT, "w") as f:
            json.dump({"tijd": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "fout": f"{type(e).__name__}: {e}"[:300], "aantal": 0, "opdrachten": []}, f)
        sys.exit(1)
