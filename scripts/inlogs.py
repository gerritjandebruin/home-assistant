"""Leg geslaagde inlogs op Home Assistant vast.

Home Assistant logt een geslaagde inlog niet. Elke inlog maakt wel een
vernieuwingstoken aan in /config/.storage/auth. Dit script vergelijkt die
tokens met de vorige keer, schrijft nieuwe naar /config/inlogs.log
(tijd, gebruiker, app, IP-adres) en geeft de laatste tien als JSON terug
voor sensor.inlogs. Het IP-adres is dat van het eerste gebruik van het
token, dus van de inlog zelf zolang het script vaak genoeg draait.
"""
import json
import os

AUTH = "/config/.storage/auth"
GEZIEN = "/config/.inlogs_gezien.json"
LOG = "/config/inlogs.log"


def app(t):
    if t["token_type"] == "long_lived_access_token":
        return "token " + (t.get("client_name") or "?")
    c = t.get("client_id") or ""
    if "android" in c:
        return "Android-app"
    if "ios" in c:
        return "iOS-app"
    if "debruinhoegee" in c:
        return "browser (internet-URL)"
    return "browser (" + c + ")"


data = json.load(open(AUTH))["data"]
namen = {u["id"]: u["name"] for u in data["users"]}
tokens = [t for t in data["refresh_tokens"] if t["token_type"] != "system"]
eerste = not os.path.exists(GEZIEN)
gezien = set() if eerste else set(json.load(open(GEZIEN)))
nieuw = sorted((t for t in tokens if t["id"] not in gezien), key=lambda t: t["created_at"])
if nieuw and not eerste:
    with open(LOG, "a") as f:
        for t in nieuw:
            f.write("\t".join([t["created_at"][:19] + "Z", namen.get(t["user_id"], "?"),
                               app(t), t.get("last_used_ip") or "?"]) + "\n")
# alleen tokens die nog bestaan; opgeruimde vallen zo vanzelf uit de lijst
json.dump(sorted(t["id"] for t in tokens), open(GEZIEN, "w"))

regels = open(LOG).read().splitlines()[-10:] if os.path.exists(LOG) else []
inlogs = [dict(zip(["tijd", "gebruiker", "app", "ip"], r.split("\t"))) for r in reversed(regels)]
print(json.dumps({"laatste": inlogs[0]["tijd"] if inlogs else "geen", "inlogs": inlogs}))
