#!/bin/bash
# Zet de SMA ID-inlog voor scripts/sma_portal.py in secrets.yaml (vervangt bestaande regels).
read -r -p "SMA ID (e-mail): " U
read -r -s -p "Wachtwoord: " P; echo
SMA_U="$U" SMA_P="$P" python3 - <<'PY'
import json, os, re
f = "/config/secrets.yaml"
t = open(f).read()
t = re.sub(r"(?m)^sma_portal_(username|password):.*\n?", "", t)
if t and not t.endswith("\n"):
    t += "\n"
t += "sma_portal_username: %s\nsma_portal_password: %s\n" % (json.dumps(os.environ["SMA_U"]), json.dumps(os.environ["SMA_P"]))
open(f, "w").write(t)
PY
echo "Opgeslagen. Test:"
docker exec homeassistant python3 /config/scripts/sma_portal.py 2>&1 | sed 's/"tijd".*//'
