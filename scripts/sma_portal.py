"""Leest accu en energiebalans van de SMA-thuisaccu uit Sunny Portal (ennexOS) en print JSON.

Tijdelijke route zolang de omvormer lokaal niet bereikbaar is (geen gebruikerswachtwoord, Modbus uit).
Gebruikt de interne API van het portaal; kan breken als SMA die wijzigt.
Inlog: sma_portal_username en sma_portal_password in /config/secrets.yaml.
Tokens worden gecachet in /config/.sma_portal_token.json (access 5 min, refresh 48 uur).
"""
import json, os, sys, time
import requests
import yaml

PLANT = "19108449"
TOKEN_URL = "https://login.sma.energy/auth/realms/SMA/protocol/openid-connect/token"
API = "https://uiapi.sunnyportal.com/api/v1/"
CLIENT = "SPpbeOS"
CACHE = "/config/.sma_portal_token.json"


def bewaar(tok):
    tok["expires_at"] = time.time() + tok["expires_in"] - 30
    tok["refresh_expires_at"] = time.time() + tok.get("refresh_expires_in", 0) - 60
    fd = os.open(CACHE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(tok, f)
    return tok["access_token"]


def token():
    try:
        with open(CACHE) as f:
            tok = json.load(f)
        if tok["expires_at"] > time.time():
            return tok["access_token"]
        if tok["refresh_expires_at"] > time.time():
            r = requests.post(TOKEN_URL, data={"grant_type": "refresh_token", "client_id": CLIENT, "refresh_token": tok["refresh_token"]}, timeout=10)
            if r.ok:
                return bewaar(r.json())
    except (OSError, ValueError, KeyError):
        pass
    with open("/config/secrets.yaml") as f:
        s = yaml.safe_load(f)
    r = requests.post(TOKEN_URL, data={"grant_type": "password", "client_id": CLIENT, "scope": "openid",
                                       "username": s["sma_portal_username"], "password": s["sma_portal_password"]}, timeout=10)
    r.raise_for_status()
    return bewaar(r.json())


def main():
    r = requests.get(API + "widgets/energybalance", params={"componentId": PLANT},
                     headers={"Authorization": "Bearer " + token()}, timeout=10)
    r.raise_for_status()
    e = r.json()
    soc = e.get("batteryStateOfCharge")
    print(json.dumps({
        "soc": round(soc * 100) if soc is not None else None,
        "laden": e.get("batteryCharging"),
        "ontladen": e.get("batteryDischarging"),
        "pv": e.get("pvGeneration"),
        "verbruik": e.get("totalConsumption"),
        "netafname": e.get("externalConsumption"),
        "teruglevering": e.get("feedIn"),
        "tijd": e.get("time"),
    }))


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:  # command_line: lege uitvoer = unavailable, fout naar het HA-log
        print(f"sma_portal: {type(ex).__name__}: {ex}"[:300], file=sys.stderr)
        sys.exit(1)
