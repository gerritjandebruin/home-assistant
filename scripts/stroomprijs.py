"""Stroomprijs van de komende dagen schatten uit de NED-voorspelling van zon en wind.

Zelfde model als de skill `stroomprijs` in de kennisbank: lineaire regressie van de uurprijs
(Frank, day-ahead) op voorspelde zon+wind in GW, weekend en uur van de dag, getraind op de
afgelopen vier weken. Draait via packages/stroomprijs.yaml; de uitkomst staat in
/config/.stroomprijs.json en daaruit leest sensor.stroomprijs_schatting.

Schrijft alleen uren waarvoor Frank nog geen prijs heeft. Prijzen van afgelopen dagen worden
gecachet in /config/.stroomprijs_frank.json, want die veranderen niet meer.

NED-sleutel: ned_api_key in /config/secrets.yaml.
"""
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

import numpy as np
import yaml

TZ = ZoneInfo("Europe/Amsterdam")
UIT = "/config/.stroomprijs.json"
CACHE = "/config/.stroomprijs_frank.json"
UA = "Mozilla/5.0 (X11; Linux x86_64) ha-ne-stroomprijs"  # Cloudflare weigert de Python-UA
BRONNEN = {"zon": 2, "wind_land": 1, "wind_zee": 17}
BTW = 1.21
WEKEN = 4


def uur(iso):
    t = dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(TZ)
    return t.replace(minute=0, second=0, microsecond=0)


def get(url, headers, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **headers})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def ned(key, start, eind):
    """GW zon+wind per uur (voorspelling)."""
    gw = {}
    for naam, typ in BRONNEN.items():
        page = 1
        while True:
            q = {"point": 0, "type": typ, "granularity": 5, "granularitytimezone": 1, "classification": 1,
                 "activity": 1, "validfrom[after]": start.isoformat(), "validfrom[strictly_before]": eind.isoformat(),
                 "itemsPerPage": 200, "page": page}
            part = get("https://api.ned.nl/v1/utilizations?" + urllib.parse.urlencode(q),
                       {"X-AUTH-TOKEN": key, "Accept": "application/json"})
            for x in part:
                gw.setdefault(uur(x["validfrom"]), {})[naam] = (x["capacity"] or 0) / 1e6
            if len(part) < 200:
                break
            page += 1
    return {t: sum(v.values()) for t, v in gw.items() if len(v) == len(BRONNEN)}


def frank_dag(dag):
    q = {"query": 'query { marketPrices(date: "%s", resolution: PT15M) { electricityPrices '
                  '{ from marketPrice marketPriceTax sourcingMarkupPrice energyTaxPrice } } }' % dag}
    d = get("https://frank-graphql-prod.graphcdn.app/", {"Content-Type": "application/json"}, json.dumps(q).encode())
    return ((d.get("data") or {}).get("marketPrices") or {}).get("electricityPrices") or []


def prijzen(start, eind, vandaag):
    """Marktprijs en all-in per uur (€/kWh), en de vaste opslag (inkoop + energiebelasting)."""
    try:
        with open(CACHE) as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    markt, allin, opslag = {}, {}, None
    d = start
    while d < eind:
        sleutel = d.isoformat()
        rijen = cache.get(sleutel) if d < vandaag else None
        if rijen is None:
            rijen = frank_dag(d)
            if d < vandaag and rijen:
                cache[sleutel] = rijen
        for r in rijen:
            t = uur(r["from"])
            markt.setdefault(t, []).append(r["marketPrice"])
            allin.setdefault(t, []).append(r["marketPrice"] + r["marketPriceTax"] + r["sourcingMarkupPrice"] + r["energyTaxPrice"])
            opslag = r["sourcingMarkupPrice"] + r["energyTaxPrice"]
        d += dt.timedelta(1)
    grens = (vandaag - dt.timedelta(weeks=WEKEN + 1)).isoformat()
    cache = {k: v for k, v in cache.items() if k >= grens}
    with open(CACHE, "w") as f:
        json.dump(cache, f)
    gem = lambda m: {k: sum(v) / len(v) for k, v in m.items()}
    return gem(markt), gem(allin), opslag


def kenmerken(t, gw):
    return [gw, float(t.weekday() >= 5)] + [float(t.hour == h) for h in range(24)]


def fit(uren, gw, markt):
    X = np.array([kenmerken(t, gw[t]) for t in uren])
    y = np.array([markt[t] for t in uren])
    return np.linalg.lstsq(X, y, rcond=None)[0]


def main():
    with open("/config/secrets.yaml") as f:
        key = yaml.safe_load(f)["ned_api_key"]
    nu = dt.datetime.now(TZ)
    vandaag = nu.date()
    start = vandaag - dt.timedelta(weeks=WEKEN)
    gw = ned(key, start, vandaag + dt.timedelta(days=15))
    markt, allin, opslag = prijzen(start, vandaag + dt.timedelta(days=2), vandaag)
    train = sorted(t for t in markt if t in gw)
    if len(train) < 24 * 7:
        raise RuntimeError(f"te weinig trainingsuren ({len(train)})")
    c = fit(train, gw, markt)

    # backtest: de laatste 3 bekende dagen voorspellen met een model zonder die dag en later
    fouten = []
    for d in sorted({t.date() for t in train})[-3:]:
        cc = fit([t for t in train if t.date() < d], gw, markt)
        te = [t for t in train if t.date() == d]
        p = np.array([np.dot(kenmerken(t, gw[t]), cc) for t in te])
        fouten.append(float(np.mean(abs(p - np.array([markt[t] for t in te])))) * BTW)

    begin = nu.replace(minute=0, second=0, microsecond=0)
    schatting = [[t.isoformat(), round(float(np.dot(kenmerken(t, gw[t]), c)) * BTW + opslag, 3)]
                 for t in sorted(gw) if t >= begin and t not in allin]
    uit = {
        "berekend": nu.isoformat(timespec="minutes"),
        "tot": max(gw).isoformat(timespec="minutes"),
        "fout_per_uur": round(sum(fouten) / len(fouten), 3),
        "eur_per_gw": round(float(c[0]) * BTW, 4),
        "schatting": schatting,
    }
    tmp = UIT + ".tmp"
    with open(tmp, "w") as f:
        json.dump(uit, f)
    os.replace(tmp, UIT)
    print(json.dumps({k: v for k, v in uit.items() if k != "schatting"} | {"uren": len(schatting)}))


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:  # noqa: BLE001
        print(json.dumps({"status": "fout", "fout": f"{type(ex).__name__}: {ex}"[:300]}))
        sys.exit(1)
