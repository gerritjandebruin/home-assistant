# Gasmeterlezer

Lokale Home Assistant-add-on die de analoge gasmeter (Schlumberger G4) uitleest via de Shelly Camera. Op een bericht op `gasmeter/trigger` pakt hij een paar frames van de RTSP-stream, zet het telwerk recht, snijdt per cijferrol een vak uit en laat een klein neuraal netwerk (CNN) de rolstand herkennen. De uitkomst gaat via MQTT discovery naar het apparaat **Gasmeter**:

| Entity | Inhoud |
| --- | --- |
| `sensor.gasmeter_stand` | stand in m³ (`total_increasing`), alleen bij status ok |
| `sensor.gasmeter_ruwe_lezing` | gelezen cijfers, `?` voor rollen die niet gelezen worden |
| `sensor.gasmeter_status` | `ok`, `onleesbaar`, `lager dan vorige` of `te grote sprong` |
| `sensor.gasmeter_laatste_lezing` | tijdstip van de laatste geslaagde lezing |

## Werking

Met `own_model: true` in `rois.yaml` (sinds 1.0.7) leest `app/eigen.py`: het venster van het telwerk zoeken, per rol een klein eigen netwerk, en dan de stand kiezen die bij alle vijf rollen samen past. Model, voorbewerking en decimalen hieronder gelden dan alleen voor de terugval met `own_model: false` en voor de regels in `automatisch.jsonl`; de controle geldt altijd.

- **Model:** `dig-class100-0180-s2-q.tflite` (100 klassen, rolstand in tiende cijfers). Op de testframes las dit model alle vier leesbare rollen 25 van de 25 keer goed; `dig-cont_0900_s3_q.tflite` haalde de drempel op die beelden meestal niet.
- **Voorbewerking** zoals AI-on-the-edge: vak schalen naar 20x32, RGB, waarden 0-255. Rollen combineren met dezelfde overgangslogica (`PointerEvalHybridNew`).
- **Controle:** de add-on wacht tot het beeld niet meer egaal zwart of wit is en de helderheid stabiel is (vlak na het uitzetten van de privacymodus komt eerst zwart, dan overbelicht wit), bewaart 12 s lang twee frames per seconde en leest de 3 scherpste (er zitten wazige frames tussen), meerderheid moet gelijk zijn; een rol voor hele m³ met zekerheid onder `min_confidence` maakt de lezing onleesbaar; niet lager dan de vorige geldige stand; niet meer dan `max_m3_per_hour` per uur sinds de vorige, bij een pauze van meer dan een dag ook niet meer dan `max_m3_per_dag` per dag (steeds plus 1 m³). De vorige stand staat in `/data/state.json`.
- **Voorste rollen:** met de gaskast dicht (alleen IR) zijn rol 1 tot en met 3 te wazig; het model leest de 3 van rol 3 dan als 1. Met `read: false` in `rois.yaml` komen die cijfers uit de vorige stand (of `startwaarde`), met overloop als de gelezen rollen van 99 naar 00 gaan. Een gat van meer dan 50 m³ tussen twee geldige lezingen gaat dus mis.
- **Decimalen:** drie, alleen met wit licht. Een rode rol wordt rechtgezet (`shear`), als groen kanaal met opgerekt contrast gelezen, en negen keer met een iets verschoven vak; pas bij zeven gelijke lezingen telt het cijfer. Een onzekere decimaal vervalt met de decimalen erachter, zonder de lezing af te keuren (`betrouwbare_decimalen` in de attributen). Verschillen de frames een paar liter, dan telt de mediaan. Een daling van minder dan 0,1 m³ geldt als leesruis: de vorige stand blijft staan.
- **Controlebeelden:** `/share/gasmeter/laatste/` met het frame, het rechtgezette beeld met vakken, een uitsnede per rol en `lezing.json`.

## Beelden voor bijtrainen

Met `dataset_opslaan: true` bewaart de add-on per lezing het scherpste beeld in `/share/gasmeter/dataset/`: van een goedgekeurde lezing alleen het telwerk met een ruime rand, anders het hele beeld. In `automatisch.jsonl` komt per beeld een regel met de plek van de uitsnede (`uitsnede`, `null` bij een heel beeld) en de modeluitkomst per rol, niet gecontroleerd. Coordinaten, ook die in `labels.csv`, gelden altijd voor het hele beeld. Met het oog gelezen labels staan in `labels.csv`. Bij `dataset_max_mb` stopt het opslaan met een logregel; er wordt niets verwijderd. Een opslagfout raakt de lezing niet.

## Configuratie

`rois.yaml` (hoek, draaipunt, vakken `[x, y, b, h]`) wordt bij elke trigger opnieuw gelezen van `/homeassistant/addons/gasmeter_reader/rois.yaml`, dus uit de config-repo; de kopie in de image is de terugval. Een gewijzigde broncode in de config-repo moet je naar `/addons/gasmeter_reader` kopiëren en dan de add-on opnieuw bouwen.

## Bron en licentie

De modellen en de lees- en combinatielogica komen uit [AI-on-the-edge-device](https://github.com/jomjol/AI-on-the-edge-device) van jomjol c.s. (commit `04fad5d`), hier als aangepaste Python-versie. Gebruik onder hun Dual Use License, die privé en niet-commercieel gebruik toestaat: zie [models/Licence-AI-on-the-edge.md](models/Licence-AI-on-the-edge.md). Deze add-on is geen product van de oorspronkelijke auteurs.
