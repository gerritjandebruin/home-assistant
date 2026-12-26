# Eigen model trainen

Alleen nodig om `models/eigen.npz` opnieuw te maken; de add-on gebruikt deze map niet.

1. Zet de beelden (`2026*.jpg`) en `automatisch.jsonl` uit `/share/gasmeter/dataset/` tijdelijk in deze map. Commit ze niet. Hele beelden en uitsneden mogen door elkaar; de plek van een uitsnede komt uit `automatisch.jsonl`.
2. `standen.txt` heeft per regel het lokale tijdstip (`dd-uu:mm`) vanaf wanneer een met het oog gelezen stand geldt; `?` is een onzeker cijfer. De stand van de laatste rol staat apart in `data.py` (`D3`).
3. `python vensters.py` zoekt per beeld het telwerk en schrijft `T.npz` en overzichten om na te kijken.
4. `python train.py f0` tot en met `f4` trainen zonder een vijfde van de standen, `oud` zonder de camerastand van voor 24-12-2026 17:05. `python test.py a`, `b` of `c` test die modellen met de echte leescode.
5. `python train.py all 40000` maakt `model_all.npz`; zet dat neer als `../models/eigen.npz`.

Nodig: `opencv-python-headless`, `numpy`, `scikit-learn`, `pyyaml`, `ai-edge-litert`, `paho-mqtt` en `requests`.
