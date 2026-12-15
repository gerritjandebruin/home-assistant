"""Dagelijks laadschema voor de SMA-thuisaccu op basis van de Frank-prijzen.

Draait om 13:00 (automation in packages/accu_plan.yaml), als de prijzen voor morgen er zijn.
Plant van het huidige uur tot het einde van de bekende prijzen (morgen 24:00) met dynamisch
programmeren over de laadtoestand, en schrijft de eerste 24 uur als dagelijkse tijdvensters
naar Sunny Portal (Tijdvenstergestuurd opladen):
  - laden: venster op LAADVERMOGEN, laadt van het net;
  - vasthouden: venster op 0 W, de accu laadt noch ontlaadt (bv. niet in de auto);
  - geen venster: eigen verbruik, de accu ontlaadt op de vraag van het huis.
Omdat alle vensters "dagelijks" zijn en het schema elke dag om 13:00 wordt vervangen, geldt
een venster na 13:00 voor vandaag en een venster vóór 13:00 voor morgen.
Laden en ontladen pas bij minstens DREMPEL prijsverschil; anders houdt het plan de accu vast.
Na de bekende prijzen kijkt het plan tot HORIZON uur vooruit met de NED-schatting
(sensor.stroomprijs_schatting) min de foutmarge, zodat een dure dag na morgen telt. Op die
geschatte uren laadt het plan niet van het net; ze tellen alleen als kans om duur te ontladen.
Drempel en eindwaarde rekenen alleen met bekende prijzen.
Met --vast-tot houdt het plan de accu tot dat moment hoe dan ook vast (helper in HA).
Met --auto=uit hangt de Tesla niet aan de Peblar en mag de accu ook 's nachts ontladen; bij in- en
uitpluggen plant de automation opnieuw met --forceer (dan mag het ook vóór 13:00, met de prijzen
die er zijn).

Met --vol laadt het de komende 24 uur van het net tot de accu vol is (knop Volladen in HA); de
automation plant opnieuw zodra hij op 100 % staat.

Gebruik: accu_plan.py [--droog] [--forceer] [--vol] [--vast-tot=ISO] [--auto=aan|uit] [--soc=PROCENT] VAN PRIJZEN  (begintijd ISO, kommalijst all-in-prijzen)
Uitvoer: één regel JSON. Exitcode 0 = geschreven of al gedaan vandaag, 2 = prijzen voor
morgen nog niet binnen, 1 = fout.
"""
import datetime as dt
import json
import sqlite3
import statistics
import sys
from collections import defaultdict
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, "/config/scripts")
import sma_portal  # noqa: E402  (token en API-basis)

TZ = ZoneInfo("Europe/Amsterdam")
DB = "file:/config/home-assistant_v2.db?mode=ro"
STATUS = "/config/.accu_plan.json"
CONFIG_URL = sma_portal.API + "plants/" + sma_portal.PLANT + "/energymanagement"

CAP = 6.56            # kWh, twee HS-BM-3.28-modules
MIN_SOC = 0.05        # de omvormer ontlaadt tot ~5 %
ETA = 0.95            # rendement per richting (laden en ontladen)
P_MAX = 5.0           # kW laden/ontladen
LAADVERMOGEN = 3.0    # kW netladen in een laadvenster
HOUD = 0.0            # kW: een venster van 0 W houdt de accu vast zonder te laden (getest 8-12-2026)
STAP = 0.05           # kWh resolutie van de laadtoestand
VENSTER_KOSTEN = 0.002  # € per venster-uur, zodat gelijkwaardige uren geen venster krijgen
# € per kWh: minimaal verschil tussen de ontlaadprijs en de goedkoopste laadprijs in het plan, incl.
# rendementsverlies (keuze 8-12-2026, rendement plus slijtage plus marge). Werkt als boete per
# ontladen kWh; de waarde van een kWh in de accu aan het eind is wat bijladen kost.
DREMPEL = 0.15
# Uren waarin Frank de Tesla laadt: dan nooit ontladen, anders loopt de accu leeg in de auto.
# Het huisverbruik komt die uren van het net, tegen de nachtprijs. Geldt alleen als de Tesla aan
# de Peblar hangt (--auto=aan, de standaard).
AUTO_UREN = set(range(22, 24)) | set(range(0, 6))
HORIZON = 48          # uur vooruit vanaf nu, aangevuld met de prijsschatting
INKOOPVERGOEDING = 0.01815  # €/kWh incl. btw; Frank rekent hem op afname en betaalt hem op teruglevering
# energiebelasting per kWh incl. btw (schijf 1); 2027 volgens het gecorrigeerde Belastingplan 2027
ENERGIEBELASTING = {2026: 0.11085, 2027: 0.1065}
SLIM_TERUGLEVEREN = False  # Frank-dienst: ~15 % bonus op overdag teruggeleverde kWh
DAGEN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def db_state(c, entity):
    row = c.execute("""select s.state, a.shared_attrs from states s
        join states_meta m on m.metadata_id = s.metadata_id
        left join state_attributes a on a.attributes_id = s.attributes_id
        where m.entity_id = ? order by s.last_updated_ts desc limit 1""", (entity,)).fetchone()
    if not row:
        return None, {}
    return row[0], json.loads(row[1]) if row[1] else {}


def uurprijzen(van, csv):
    """All-in-prijs per uur (gemiddelde van de kwartieren), sleutel = begin van het uur, lokaal.

    De automation geeft het prices-attribuut van de Frank-sensor mee als begintijd plus een
    kommalijst; de recorder bewaart dat attribuut niet."""
    t = dt.datetime.fromisoformat(van).astimezone(TZ)
    waarden = [float(x) for x in csv.split(",") if x]
    stap_min = 15 if len(waarden) > 60 else 60
    per_uur = defaultdict(list)
    for i, w in enumerate(waarden):
        u = t + dt.timedelta(minutes=stap_min * i)
        per_uur[u.replace(minute=0)].append(w)
    return {u: sum(v) / len(v) for u, v in per_uur.items()}


def schatting(c, prijs, start):
    """Vult de uren na de bekende prijzen aan met de NED-schatting min de foutmarge, tot HORIZON.

    Geeft de set geschatte uren terug. De marge maakt latere uren voorzichtig goedkoper: laden nu
    voor later loont dan alleen als het ook bij een tegenvallende schatting loont."""
    _, a = db_state(c, "sensor.stroomprijs_schatting")
    try:
        marge = float(a.get("fout_per_uur") or 0.05)
        reeks = [(dt.datetime.fromisoformat(t).astimezone(TZ), float(p)) for t, p in a.get("schatting") or []]
    except (TypeError, ValueError):
        return set()
    eind = start + dt.timedelta(hours=HORIZON)
    laatste = max(prijs)
    geschat = set()
    for t, p in reeks:
        t = t.replace(minute=0, second=0, microsecond=0)
        if laatste < t < eind and t not in prijs:
            prijs[t] = p - marge
            geschat.add(t)
    return geschat


def verbruiksprofiel(c, nu):
    """Gemiddeld huisverbruik (kW) per uur van de dag over 14 dagen, zonder auto en accu."""
    ids = {}
    for e in ["sensor.meterkast_energiemeter_vermogen", "sensor.peblar_ev_charger_vermogen",
              "sensor.thuisaccu_vermogen", "sensor.thuisaccu_pv_vermogen"]:
        r = c.execute("select id from statistics_meta where statistic_id = ?", (e,)).fetchone()
        ids[e] = r[0] if r else None
    van = (nu - dt.timedelta(days=14)).timestamp()
    reeks = {}
    for e, i in ids.items():
        reeks[e] = dict(c.execute("select start_ts, mean from statistics where metadata_id = ? and start_ts >= ?",
                                  (i, van)).fetchall()) if i else {}
    per_uur = defaultdict(list)
    for t, net in reeks["sensor.meterkast_energiemeter_vermogen"].items():
        if net is None:
            continue
        last = net - (reeks["sensor.peblar_ev_charger_vermogen"].get(t) or 0) \
            - (reeks["sensor.thuisaccu_vermogen"].get(t) or 0) \
            + (reeks["sensor.thuisaccu_pv_vermogen"].get(t) or 0)
        per_uur[dt.datetime.fromtimestamp(t, TZ).hour].append(last / 1000)
    return {h: max(0.15, statistics.fmean(v)) if v else 0.4 for h, v in
            ((h, per_uur.get(h, [])) for h in range(24))}


def pv_profiel(c, uren):
    """Verwachte PV (kWh) per uur uit Forecast.Solar-dagtotalen, verdeeld als sinus 08:30-16:30."""
    vandaag, _ = db_state(c, "sensor.energy_production_today_remaining")
    morgen, _ = db_state(c, "sensor.energy_production_tomorrow")
    totalen = {}
    for dag, waarde in ((uren[0].date(), vandaag), (uren[0].date() + dt.timedelta(days=1), morgen)):
        try:
            totalen[dag] = float(waarde)
        except (TypeError, ValueError):
            totalen[dag] = 0.0
    import math
    vorm = {h: max(0.0, math.sin(math.pi * (h + 0.5 - 8.5) / 8)) for h in range(24)}
    out = {}
    for t in uren:
        dagvorm = [vorm[h] for h in range(24) if t.date() != uren[0].date() or h >= uren[0].hour]
        som = sum(dagvorm) or 1
        out[t] = totalen.get(t.date(), 0.0) * vorm[t.hour] / som
    return out


def terugleverwaarde(t, prijs):
    """Wat een teruggeleverde kWh oplevert, uit de all-in-prijs van dat moment.

    Frank betaalt voor teruglevering de marktprijs plus de inkoopvergoeding (0,01815 €/kWh), en
    rekent geen terugleverkosten. All-in = marktprijs x 1,21 + inkoopvergoeding + energiebelasting
    (incl. btw). Tot en met 2026 saldeert de teruglevering ook energiebelasting en btw weg, dus is
    hij de all-in-prijs waard. Daarna alleen de kale marktprijs plus de inkoopvergoeding; die kan
    negatief zijn. Met Slim Terugleveren komt er overdag ~15 % bovenop een positieve marktprijs.
    """
    if t.year < 2027:
        return prijs
    eb = ENERGIEBELASTING.get(t.year, ENERGIEBELASTING[max(ENERGIEBELASTING)])
    markt = (prijs - INKOOPVERGOEDING - eb) / 1.21
    if SLIM_TERUGLEVEREN and markt > 0 and 8 <= t.hour < 17:
        markt *= 1.15
    return markt + INKOOPVERGOEDING


def eindwaarde(prijs, uren):
    """Waarde van een kWh in de accu aan het eind van het plan: wat bijladen op het goedkoopste uur kost."""
    return min(prijs[t] for t in uren) / ETA


def stap(soc, actie, last, pv):
    """Eén uur simuleren. Geeft (nieuwe soc, netafname kWh, teruglevering kWh, ontladen kWh)."""
    net = last - pv
    vloer = CAP * MIN_SOC
    afname = terug = d = 0.0
    if net >= 0:
        if actie == "normaal":
            d = min(net, max(0.0, soc - vloer) * ETA, P_MAX)
            soc -= d / ETA
            afname = net - d
        else:
            afname = net
    else:
        c = min(-net, (CAP - soc) / ETA, P_MAX)
        soc += c * ETA
        terug = -net - c
    if actie in ("laden", "houden"):
        p = LAADVERMOGEN if actie == "laden" else HOUD
        c = min(p, max(0.0, (CAP - soc) / ETA))
        soc += c * ETA
        afname += c
    return min(CAP, soc), afname, terug, d


def plan(soc0, uren, prijs, last, pv, vast_tot=None, auto=True, geschat=frozenset(), vol=False):
    n = len(uren)
    niveaus = int(round(CAP / STAP)) + 1
    idx = lambda s: min(niveaus - 1, max(0, int(round(s / STAP))))

    def waarde(kosten, s):
        # lineair interpoleren tussen de roosterpunten; afronden naar het dichtstbijzijnde punt
        # liet het plan bij een tussenstand energie "winnen" en zo onterecht ontladen
        x = min(niveaus - 1.0, max(0.0, s / STAP))
        i = min(niveaus - 2, int(x))
        f = x - i
        return kosten[i] * (1 - f) + kosten[i + 1] * f
    # drempel en eindwaarde alleen op bekende prijzen: de schatting min de marge zou bewaren te goedkoop maken
    bekend = [t for t in uren if t not in geschat] or uren
    p_min = min(prijs[t] for t in bekend)
    # boete per ontladen kWh, zodat ontladen pas loont bij DREMPEL boven de goedkoopste laadprijs
    straf = max(0.0, DREMPEL - p_min * (1 / ETA ** 2 - 1))
    kosten = [s * STAP * eindwaarde(prijs, bekend) * -1 for s in range(niveaus)]  # waarde van wat overblijft
    keuze = [[None] * niveaus for _ in range(n)]
    for k in range(n - 1, -1, -1):
        t = uren[k]
        nieuw = [0.0] * niveaus
        if vol:  # handmatig volladen: overal laden; een volle accu houdt het venster vast
            mogelijk = ("laden",)
        elif vast_tot and t < vast_tot:
            mogelijk = ("houden",)
        elif auto and t.hour in AUTO_UREN:
            mogelijk = ("houden", "laden")
        else:
            mogelijk = ("normaal", "houden", "laden")
        if t in geschat and not vol:  # op een geschatte prijs nooit van het net laden
            mogelijk = tuple(a for a in mogelijk if a != "laden")
        for s in range(niveaus):
            beste = None
            for actie in mogelijk:
                s2, af, terug, d = stap(s * STAP, actie, last[t.hour], pv[t])
                c = af * prijs[t] - terug * terugleverwaarde(t, prijs[t]) + d * straf + waarde(kosten, s2)
                if actie != "normaal":
                    c += VENSTER_KOSTEN
                if beste is None or c < beste[0] - 1e-9:
                    beste = (c, actie)
            nieuw[s], keuze[k][s] = beste
        kosten = nieuw
    # vooruit lopen
    s, acties, verloop = soc0, [], []
    for k, t in enumerate(uren):
        a = keuze[k][idx(s)]
        acties.append(a)
        s, _, _, _ = stap(s, a, last[t.hour], pv[t])
        verloop.append(round(s / CAP * 100))
    return acties, verloop, kosten[idx(soc0)]


def doorrekenen(soc0, uren, acties, prijs, last, pv, geschat=frozenset()):
    """Energiekosten van een reeks acties, min de waarde van wat er aan het eind in de accu zit."""
    s, totaal = soc0, 0.0
    for t, a in zip(uren, acties):
        s, af, terug, _ = stap(s, a, last[t.hour], pv[t])
        totaal += af * prijs[t] - terug * terugleverwaarde(t, prijs[t])
    return totaal - s * eindwaarde(prijs, [t for t in uren if t not in geschat] or uren)


def vensters(uren, acties):
    """Aaneengesloten uren met dezelfde actie (behalve normaal) als dagelijkse vensters."""
    out = []
    for t, a in zip(uren, acties):
        if a == "normaal":
            continue
        eind = t + dt.timedelta(hours=1)
        if out and out[-1]["actie"] == a and out[-1]["eind"] == t:
            out[-1]["eind"] = eind
        else:
            out.append({"actie": a, "begin": t, "eind": eind})
    # een venster van 24 uur heeft gelijke begin- en eindtijd; dat splitsen we in twee helften
    gesplitst = []
    for v in out:
        if v["eind"] - v["begin"] >= dt.timedelta(hours=24):
            midden = v["begin"] + dt.timedelta(hours=12)
            gesplitst += [{**v, "eind": midden}, {**v, "begin": midden}]
        else:
            gesplitst.append(v)
    return [{
        "isNominalChargingPower": False,
        "chargingPower": int(LAADVERMOGEN * 1000) if v["actie"] == "laden" else int(HOUD * 1000),
        "timestampStartLocal": v["begin"].strftime("%H:%M"),
        "timestampEndLocal": v["eind"].strftime("%H:%M"),
        "validDays": DAGEN,
    } for v in gesplitst]


def main():
    droog = "--droog" in sys.argv
    forceer = "--forceer" in sys.argv
    nu = dt.datetime.now(TZ)
    try:
        with open(STATUS) as f:
            vorige = json.load(f)
        gepland = dt.datetime.fromisoformat(vorige["tijd"]) if vorige.get("tijd") else None
        if not (droog or forceer) and vorige.get("geschreven") and vorige.get("datum") == nu.date().isoformat() \
                and (gepland is None or gepland >= nu.replace(hour=13, minute=0, second=0, microsecond=0)):
            print(json.dumps({"status": "al gepland", "vensters": vorige.get("vensters")}))
            return 0
    except (OSError, ValueError):
        pass

    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    if len(args) != 2:
        print(json.dumps({"status": "fout", "fout": "gebruik: accu_plan.py [--droog] [--forceer] [--vast-tot=ISO] VAN PRIJZEN"}))
        return 1
    vast_tot = None
    auto = "--auto=uit" not in sys.argv
    for x in sys.argv[1:]:
        if x.startswith("--vast-tot="):
            try:  # helper input_datetime; "unknown" of leeg = geen vasthouden
                vast_tot = dt.datetime.fromisoformat(x.split("=", 1)[1]).replace(tzinfo=TZ)
            except ValueError:
                pass
    c = sqlite3.connect(DB, uri=True)
    prijs = uurprijzen(*args)
    start = nu.replace(minute=0, second=0, microsecond=0)
    morgen = (start + dt.timedelta(days=1)).date()
    if forceer:
        if max(prijs) < start + dt.timedelta(hours=6):
            print(json.dumps({"status": "te weinig prijzen"}))
            return 2
    elif not droog and not any(t.date() == morgen and t.hour == 23 for t in prijs):
        print(json.dumps({"status": "prijzen morgen nog niet binnen"}))
        return 2
    geschat = schatting(c, prijs, start)
    uren = sorted(t for t in prijs if t >= start)
    last = verbruiksprofiel(c, nu)
    pv = pv_profiel(c, uren)

    h = {"Authorization": "Bearer " + sma_portal.token()}
    # laadtoestand: eerst --soc= uit HA (live), anders de laatste waarde in de database; zonder
    # bruikbare laadtoestand niet plannen (bv. net na een herstart van de omvormer)
    soc0 = None
    kandidaten = [x.split("=", 1)[1] for x in sys.argv[1:] if x.startswith("--soc=")]
    kandidaten.append(db_state(c, "sensor.sma_battery_soc_total")[0])
    for soc in kandidaten:
        try:
            soc0 = float(soc) / 100 * CAP
            break
        except (TypeError, ValueError):
            continue
    if soc0 is None:
        print(json.dumps({"status": "fout", "fout": "geen laadtoestand van de accu"}))
        return 3

    vol = "--vol" in sys.argv
    acties, verloop, kosten = plan(soc0, uren, prijs, last, pv, vast_tot, auto, geschat, vol)
    basis = doorrekenen(soc0, uren, ["normaal"] * len(uren), prijs, last, pv, geschat)
    kosten = doorrekenen(soc0, uren, acties, prijs, last, pv, geschat)
    # alleen de komende 24 uur in vensters; daarna plant de volgende run opnieuw
    n24 = min(24, len(uren))
    tf = vensters(uren[:n24], acties[:n24])

    uit = {
        "status": "droog" if droog else "geschreven",
        "datum": nu.date().isoformat(),
        "tijd": nu.isoformat(timespec="seconds"),
        "auto": auto,
        "soc_start": round(soc0 / CAP * 100),
        "vensters": [f'{v["timestampStartLocal"]}-{v["timestampEndLocal"]} {v["chargingPower"]} W' for v in tf],
        "verwachte_besparing": round(basis - kosten, 2),
        "geschat_vanaf": min(geschat).isoformat(timespec="minutes") if geschat else None,
        "plan": " ".join(f'{t:%H}{a[0]}{s}' for t, a, s in zip(uren, acties, verloop)),
    }
    if droog:
        uit["prijzen"] = " ".join(f'{t:%H}:{prijs[t]:.2f}' for t in uren)
        uit["verbruik"] = {k: round(v, 2) for k, v in last.items()}
        print(json.dumps(uit))
        return 0

    r = requests.get(CONFIG_URL, headers=h, timeout=30)
    r.raise_for_status()
    huidig = r.json()["batteryManagementConfiguration"]
    body = {
        "priorityBasedBatteryCharging": huidig["priorityBasedBatteryCharging"],
        "timeframeBasedBatteryCharging": {"isActive": True, "timeframes": tf},
    }
    r = requests.put(CONFIG_URL + "/batteryConfig", json=body, headers=h, timeout=30)
    r.raise_for_status()
    uit["geschreven"] = True
    with open(STATUS, "w") as f:
        json.dump(uit, f)
    print(json.dumps(uit))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as ex:
        print(json.dumps({"status": "fout", "fout": f"{type(ex).__name__}: {ex}"[:300]}))
        sys.exit(1)
