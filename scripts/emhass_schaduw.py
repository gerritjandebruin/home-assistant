"""EMHASS in schaduwmodus naast het accuplan: rekent, publiceert sensoren, stuurt niets.

Geeft EMHASS (add-on 5b918bf2_emhass) dezelfde invoer als scripts/accu_plan.py, zodat de plannen
vergelijkbaar zijn: de Frank-prijzen per uur, het verbruiksprofiel van 14 dagen, de terugleverwaarde,
de laadtoestand, het prijsverschil als boete per ontladen kWh (weight_battery_discharge), geen
ontladen in de Tesla-uren en tot "vasthouden tot", en de waarde van wat er aan het eind in de accu
zit. Alleen de zon haalt EMHASS zelf bij Forecast.Solar, per uur en per dakvlak. Na de bekende
prijzen kijkt het net als het accuplan tot 48 uur vooruit met de NED-schatting min de foutmarge; op
die geschatte uren mag het niet van het net laden (afname begrensd op het huisverbruik). Drempel en
eindwaarde rekenen alleen met bekende prijzen. De solver zoekt door tot het optimum (marge 0).
Met --vol=aan (knop Volladen) staat het laden vast: vanaf nu op LAADVERMOGEN tot de accu vol is, via
een oplopende ondergrens voor de laadtoestand; pas daarna is het plan vrij.

Anders dan het accuplan rekent het per kwartier, met de kwartierprijzen van Frank; het verbruik is
per uur, gelijk over de vier kwartieren.

Gebruik: emhass_schaduw.py [--vast-tot=ISO] [--auto=aan|uit] [--vol=aan|uit] [--soc=PROCENT] VAN PRIJZEN
Uitvoer: één regel JSON. EMHASS publiceert sensor.p_batt_forecast, sensor.soc_batt_forecast enz.
"""
import datetime as dt
import json
import math
import sys

import requests
import yaml

sys.path.insert(0, "/config/scripts")
import accu_plan as ap  # noqa: E402

URL = "http://5b918bf2-emhass:5000/action/"
NET_MAX = 17000  # W, maximum_power_from_grid in de EMHASS-config


def kwartierprijzen(van, csv):
    """All-in-prijs per kwartier; komen er uurprijzen binnen, dan vier gelijke kwartieren."""
    t = dt.datetime.fromisoformat(van).astimezone(ap.TZ)
    waarden = [float(x) for x in csv.split(",") if x]
    stap = 15 if len(waarden) > 60 else 60
    out = {}
    for i, w in enumerate(waarden):
        for k in range(stap // 15):
            out[t + dt.timedelta(minutes=stap * i + 15 * k)] = w
    return out


def main():
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    opties = dict(x[2:].split("=", 1) for x in sys.argv[1:] if x.startswith("--") and "=" in x)
    nu = dt.datetime.now(ap.TZ)
    # EMHASS begint op het dichtstbijzijnde kwartier (method_ts_round nearest); de reeksen moeten daar
    # ook beginnen, anders schuiven de prijzen een kwartier op
    half = nu + dt.timedelta(seconds=450)
    start = half.replace(minute=half.minute - half.minute % 15, second=0, microsecond=0)
    prijs = kwartierprijzen(*args)
    uren = sorted(t for t in prijs if t >= start)  # kwartieren, EMHASS rekent met optimization_time_step 15
    if len(uren) < 24:
        print(json.dumps({"status": "te weinig prijzen"}))
        return 2
    bekend = list(uren)
    soc = float(opties["soc"]) / 100
    auto = opties.get("auto") != "uit"
    try:
        vast_tot = dt.datetime.fromisoformat(opties.get("vast-tot", "")).replace(tzinfo=ap.TZ)
    except ValueError:
        vast_tot = None

    import sqlite3
    c = sqlite3.connect(ap.DB, uri=True)
    last = ap.verbruiksprofiel(c, nu)
    # vult prijs aan met geschatte uren na de bekende prijzen; hier per uur vier gelijke kwartieren
    for u in ap.schatting(c, prijs, start.replace(minute=0)):
        for k in range(1, 4):
            prijs[u + dt.timedelta(minutes=15 * k)] = prijs[u]
    uren = sorted(t for t in prijs if t >= start)
    p_min = min(prijs[t] for t in bekend)
    straf = max(0.0, ap.DREMPEL - p_min * (1 / ap.ETA ** 2 - 1))
    eind = ap.eindwaarde(prijs, bekend)
    beschikbaar = [0.0 if (vast_tot and t < vast_tot) or (auto and t.hour in ap.AUTO_UREN) else 1.0
                   for t in uren]
    body = {
        "prediction_horizon": len(uren),
        "solar_forecast_kwp": [1.46, 1.46],
        "load_cost_forecast": [round(prijs[t], 4) for t in uren],
        "prod_price_forecast": [round(ap.terugleverwaarde(t, prijs[t]), 4) for t in uren],
        "load_power_forecast": [round(last[t.hour] * 1000) for t in uren],
        # op geschatte uren alleen afname voor het huis, dus geen netladen (1 W speling)
        "maximum_power_from_grid": [NET_MAX if t <= bekend[-1] else round(last[t.hour] * 1000) + 1
                                    for t in uren],
        "lp_solver_mip_rel_gap": 0,
        "soc_init": round(min(1.0, max(0.0, soc)), 3),
        "soc_final": ap.MIN_SOC,
        # een overschot aan het eind is waard wat bijladen op het goedkoopste uur kost
        "battery_soc_final_reward_factor": round(eind / prijs[uren[-1]], 3) if prijs[uren[-1]] > 0 else 0.0,
        "weight_battery_discharge": round(straf, 4),
        "battery_discharge_availability": beschikbaar,
    }
    laadkwartieren = 0
    if opties.get("vol") == "aan" and body["soc_init"] < 1:
        per_kwartier = ap.LAADVERMOGEN * ap.ETA / 4 / ap.CAP
        laadkwartieren = min(len(uren) - 1, math.ceil((1 - body["soc_init"]) / per_kwartier))
        # ondergrens per kwartier geldt aan het begin ervan; naar beneden afgerond, dan is hij haalbaar
        grens = [math.floor(min(1.0, body["soc_init"] + k * per_kwartier) * 1e4) / 1e4
                 for k in range(laadkwartieren + 1)]
        body["soc_floor"] = grens + [None] * (len(uren) - len(grens))
        body["battery_charge_power_max"] = round(ap.LAADVERMOGEN * 1000)
        body["battery_discharge_availability"] = [0.0] * laadkwartieren + beschikbaar[laadkwartieren:]
    with open("/config/secrets.yaml") as f:
        h = {"Authorization": yaml.safe_load(f)["emhass_api_token"]}
    r = requests.post(URL + "naive-mpc-optim", json=body, headers=h, timeout=300)
    r.raise_for_status()
    r = requests.post(URL + "publish-data", json={}, headers=h, timeout=300)
    r.raise_for_status()
    print(json.dumps({"status": "gepland", "kwartieren": len(uren), "geschat": len(uren) - len(bekend),
                      "soc_start": round(soc * 100), "volladen_kwartieren": laadkwartieren,
                      "drempel": round(straf, 3), "geen_ontladen": int(len(uren) - sum(beschikbaar))}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as ex:
        print(json.dumps({"status": "fout", "fout": f"{type(ex).__name__}: {ex}"[:300]}))
        sys.exit(1)
