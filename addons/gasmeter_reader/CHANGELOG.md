# Changelog

## 1.0.8

- Bewaart van een goedgekeurde lezing alleen het telwerk met een ruime rand, in plaats van het hele beeld. Bij een onleesbare of afgekeurde lezing, of als het telwerk niet te vinden is, blijft het hele beeld bewaard.
- De plek van de uitsnede staat als `uitsnede` in `automatisch.jsonl`. De trainingsscripts lezen hele beelden en uitsneden door elkaar; labels houden de coordinaten van het hele beeld.
- Aan het lezen zelf verandert niets.

## 1.0.7

- Eigen klein model voor deze gasmeter (`models/eigen.npz`), getraind op met het oog gelezen beelden van ruim 100 standen. Het leest rol 4 en 5 en de drie decimalen, en ziet een 1 niet meer voor een 7 aan.
- Lijnt zelf uit op de rand van het telwerk. Een verschoven camera hoeft niet meer tot nieuwe vakken te leiden.
- Leest de rollen samen: een rol beweegt pas als de rol erachter van 9 naar 0 gaat. Een onzekere decimaal vervalt met de decimalen erachter; vindt hij het telwerk niet, dan is de lezing onleesbaar.
- Aan of uit met `own_model` in `rois.yaml`. Uit leest hij als 1.0.6, met de vakken; dat werkt bij de volgende lezing, zonder nieuwe versie.

## 1.0.6

- Beter passende vakken voor de drie rode rollen. De oude waren afgesteld op de stand ,349; bij ,467 vielen de decimalen weg zodra het beeld een pixel verschoof.
- Staat een decimaal bijna op het volgende cijfer (3,9) en is de rol erachter onzeker, dan vervalt ook die decimaal. Eerst werd dat een 3, en dan werd de lezing afgekeurd als lager dan de vorige.

## 1.0.5

- Leest drie decimalen. Voor de rode rollen haalt de add-on de scheefstand uit het beeld, rekt hij het contrast van het groene kanaal op en leest hij elke rol negen keer met een iets verschoven vak. Alleen als minstens zeven lezingen het eens zijn, telt het cijfer.
- Een onzekere decimaal en de decimalen erachter vervallen; de rest van de lezing telt gewoon. Het attribuut `betrouwbare_decimalen` laat zien hoeveel er gelezen zijn, de ruwe lezing toont een `?` voor de rest.
- Verschillen de beelden een paar liter omdat er gas stroomt, dan telt de mediaan.
- Leest hij minder dan 0,1 m³ lager dan de vorige stand, dan blijft de vorige stand staan.

## 1.0.4

- Leest nu ook de eerste decimaal, dankzij het vaste witte lampje. Voor de rode rollen gebruikt de add-on alleen het groene kanaal van het beeld. Is de decimaal onleesbaar, dan tellen de hele m³ gewoon mee en daalt de stand niet.
- Nieuwe optie `max_m3_per_dag` (standaard 20): na een langere pauze mag de stand niet meer onbeperkt met `max_m3_per_hour` per uur zijn gestegen.
- Vakken en draaihoek passen bij het lampje en de nieuwe stand van de camera.

## 1.0.3

- Nieuwe optie `dataset_opslaan` (standaard uit): bewaart per lezing het scherpste beeld en wat het model per rol ziet in `/share/gasmeter/dataset/`, om het model later te kunnen bijtrainen. Bij `dataset_max_mb` (standaard 500) stopt het opslaan; er wordt niets verwijderd. Aan het lezen zelf verandert niets.
- Vakken van rol 4 en 5 passen nu bij wit licht en de huidige stand van de camera.

## 1.0.2

- Leest de 3 scherpste frames: de add-on bewaart 12 seconden lang twee frames per seconde, want ook na het bijregelen van de belichting zitten er wazige frames tussen.
- Rol 2 en 3 komen nu, net als rol 1, uit de vorige stand (`read: false` in `rois.yaml`). Met de gaskast dicht leest het model de 3 van rol 3 als 1. Alleen rol 4 en 5 worden gelezen.

## 1.0.1

- Wacht tot de camera een bruikbaar beeld geeft. Vlak na het uitzetten van de privacymodus is het beeld eerst zwart en dan overbelicht wit, en daardoor waren alle automatische lezingen onleesbaar.
- Probeert de RTSP-stream tot 30 seconden lang te openen, want na het uitzetten van de privacymodus antwoordt de camera pas na ongeveer 10 seconden.
- De automation zet de privacymodus pas na 60 seconden weer aan (dat was 30).

## 1.0.0

- Eerste versie: leest de cijferrollen van de gasmeter via de Shelly Camera met het model `dig-class100` van AI-on-the-edge, controleert de lezing (meerderheid van 3 frames, niet lager dan de vorige stand, maximaal 3 m³/u) en publiceert via MQTT.
