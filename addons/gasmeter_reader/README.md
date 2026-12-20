# Gasmeterlezer

Lokale Home Assistant-add-on die de analoge gasmeter (Schlumberger G4) uitleest via de Shelly Camera. Op een bericht op `gasmeter/trigger` pakt hij een paar frames van de RTSP-stream, zet het telwerk recht, snijdt per cijferrol een vak uit en laat een klein neuraal netwerk (CNN) de rolstand herkennen. De uitkomst gaat via MQTT discovery naar het apparaat **Gasmeter**:

| Entity | Inhoud |
| --- | --- |
| `sensor.gasmeter_stand` | stand in m³ (`total_increasing`), alleen bij status ok |
| `sensor.gasmeter_ruwe_lezing` | gelezen cijfers, `?` voor rollen die niet gelezen worden |
| `sensor.gasmeter_status` | `ok`, `onleesbaar`, `lager dan vorige` of `te grote sprong` |
| `sensor.gasmeter_laatste_lezing` | tijdstip van de laatste geslaagde lezing |

## Werking

- **Model:** `dig-class100-0180-s2-q.tflite` (100 klassen, rolstand in tiende cijfers). Op de testframes las dit model alle vier leesbare rollen 25 van de 25 keer goed; `dig-cont_0900_s3_q.tflite` haalde de drempel op die beelden meestal niet.
- **Voorbewerking** zoals AI-on-the-edge: vak schalen naar 20x32, RGB, waarden 0-255. Rollen combineren met dezelfde overgangslogica (`PointerEvalHybridNew`).
- **Controle:** per lezing 3 frames, meerderheid moet gelijk zijn; een rol met zekerheid onder `min_confidence` maakt de lezing onleesbaar; niet lager dan de vorige geldige stand; niet meer dan `max_m3_per_hour` sinds de vorige (plus 1 m³ resolutie). De vorige stand staat in `/data/state.json`.
- **Voorste rol:** onder IR te wazig; met `read: false` in `rois.yaml` komt dat cijfer uit de vorige stand (of `startwaarde`), met overloop als de gelezen rollen van 9999 naar 0000 gaan.
- **Controlebeelden:** `/share/gasmeter/laatste/` met het frame, het rechtgezette beeld met vakken, een uitsnede per rol en `lezing.json`.

## Configuratie

`rois.yaml` (hoek, draaipunt, vakken `[x, y, b, h]`) wordt bij elke trigger opnieuw gelezen van `/homeassistant/addons/gasmeter_reader/rois.yaml`, dus uit de config-repo; de kopie in de image is de terugval. Een gewijzigde broncode in de config-repo moet je naar `/addons/gasmeter_reader` kopiëren en dan de add-on opnieuw bouwen.

## Bron en licentie

De modellen en de lees- en combinatielogica komen uit [AI-on-the-edge-device](https://github.com/jomjol/AI-on-the-edge-device) van jomjol c.s. (commit `04fad5d`), hier als aangepaste Python-versie. Gebruik onder hun Dual Use License, die privé en niet-commercieel gebruik toestaat: zie [models/Licence-AI-on-the-edge.md](models/Licence-AI-on-the-edge.md). Deze add-on is geen product van de oorspronkelijke auteurs.
