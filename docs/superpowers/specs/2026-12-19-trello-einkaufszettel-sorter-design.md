# Design: Trello Einkaufszettel-Sorter

Datum: 2026-12-19

## 1. Zweck & Hintergrund

Einkaufszettel werden in Trello als Checkliste auf einer Karte gepflegt. Die Einträge entstehen über die Woche hinweg unsortiert, und das manuelle Umsortieren in der Trello-Smartphone-App ist mühsam.

Ziel ist eine schlanke, selbst gehostete Lösung auf dem eigenen Kellerserver, die auf Knopfdruck am Smartphone die offenen Checklisten-Einträge nach der Wegführung des gewählten Supermarkts sortiert. Neue oder frei formulierte Artikel werden per KI (`agy -p`, ohne externen KI-API-Key) zugeordnet, und die Abteilungsreihenfolge je Markt lernt aus manuellen Verschiebungen in Trello automatisch mit.

## 2. Ziele, Nicht-Ziele & Anti-Ziele

**Ziele:**
- Sortieren aller Checklisten-Einträge einer Trello-Karte per Knopfdruck am Smartphone (jede Checkliste wird einzeln sortiert).
- Unterstützung mehrerer Supermärkte mit jeweils eigener Abteilungs-Wegführung; Märkte lassen sich direkt am Smartphone hinzufügen und löschen.
- Standardmäßig wird die übliche Einkaufskarte sortiert; bei Bedarf ist eine andere Karte auswählbar.
- Abgehakte und offene Einträge werden gleich behandelt und gemeinsam nach der Supermarkt-Wegführung sortiert (abgehakte Einträge werden **nicht** ans Ende geschoben).
- Sicherheitsprüfung vor dem Schreiben: Vor und nach dem KI-Lauf müssen exakt dieselben Einträge (identische IDs und Namen, nur neu sortiert) vorliegen – bei jeder Abweichung bleibt die Trello-Liste unverändert.
- Automatische Zuordnung neuer/unbekannter Artikel zu Abteilungen über `agy -p` mit lokalem, menschenlesbarem Cache.
- KI-gestütztes Lernen der Abteilungsreihenfolge anhand manuell verschobener Checklisten-Einträge (gespeichert in YAML, per Umgebungsvariable deaktivierbar).
- Vollständiger Docker-only-Betrieb (Server und Tests laufen ausschließlich in Docker).

**Nicht-Ziele:**
- Kein Bearbeiten einzelner Einkaufsartikel oder Abhaken in unserer Oberfläche (Trello bleibt die Einkaufs-App).
- Kein komplexer grafischer Drag-&-Drop-Editor für Abteilungsreihenfolgen (Pflege läuft über KI-Lernen und bei Bedarf direkt in der YAML-Datei).
- Keine Mehrbenutzer-Verwaltung oder Konten-System.

**Anti-Ziele (was das Projekt trotz funktionierender Technik unbrauchbar machen würde):**
- Abgehakte Einträge werden pauschal ans Ende geschoben statt nach der Wegführung mitsortiert.
- Ein KI-Fehler führt dazu, dass Artikel verloren gehen, dupliziert, umbenannt oder die Liste inkonsistent verändert wird.
- Ein Wechsel des Supermarkts oder eine neu angelegte Checkliste zerstört die gelernte Wegführung.
- Für jeden einzelnen Artikel wird ein eigener `agy -p`-Prozess gestartet (zu langsam vor dem Supermarkt).
- Nutzung eines externen KI-API-Keys oder lokale Installationen außerhalb von Docker.

## 3. Rahmenbedingungen

- **Docker-only:** Entwicklung, Testausführung und Betrieb auf dem Kellerserver laufen ausschließlich in Docker-Containern (`Dockerfile` + `docker-compose.yml`).
- **KI ohne API-Key:** KI-Aufrufe laufen über die CLI `agy -p` (mit `--output-format json`, `--json-schema`, `--disable-slash-commands` und Timeout). Die `agy`-Binary und ausschließlich die für die Authentifizierung nötigen Dateien unter `~/.gemini` werden in den Container gemountet, damit lokale `agy`-Sessions auf dem Host unberührt bleiben.
- **Trello REST API:** Zugriff über persönlichen Trello API-Key und Token (via Umgebungsvariablen).
- **Persistenz:** Alle konfigurierten und gelernten Daten liegen als menschenlesbare YAML-Dateien in einem gemounteten Docker-Volume (`/data`), damit sie jederzeit manuell angepasst werden können.
- **Lern-Schalter:** Die KI-Lernfunktion muss über eine Umgebungsvariable (`ENABLE_AI_LEARNING=true|false`) deaktivierbar sein.

## 4. Betrachtete Ansätze & Entscheidung

1. **Ansatz A – Schlanke mobile Web-Oberfläche + HTTP-API in einem Docker-Container (gewählt):**
   Ein Container (Python + FastAPI) liefert sowohl eine mobile, als Homescreen-Icon nutzbare Webseite (Markt-Buttons, Markt anlegen/löschen, optionale Kartenauswahl, Status-Feedback) als auch die zugrunde liegende HTTP-API aus.
   *Trade-off:* Minimales HTML/CSS zusätzlich nötig, dafür kein Pflegeaufwand in Smartphone-Kurzbefehlen, neue Märkte erscheinen sofort und Rückmeldungen (inkl. Lern-Updates) sind direkt sichtbar.
2. **Ansatz B – Reine Headless HTTP-API + Smartphone-Kurzbefehl:**
   Nur ein `POST /sort`-Endpunkt; Markt- und Kartenauswahl werden in iOS Shortcuts / Android HTTP Shortcuts gepflegt.
   *Trade-off:* Keine UI im Container, aber hoher Pflegeaufwand am Handy bei neuen Märkten und schlechtes Feedback.
3. **Ansatz C – Trigger in Trello (z. B. Markt-Labels + Polling):**
   Kein Wechsel aus der Trello-App, aber Verzögerung durch Polling (oder öffentliche Webhook-URL nötig), kein direktes Feedback und indirekter statt echtem Knopfdruck.

**Entscheidung:** Ansatz A, erweitert um das Hinzufügen und Löschen von Märkten direkt in der mobilen Oberfläche.

## 5. Funktionaler Entwurf

### 5.1 Mobile Web-Oberfläche & HTTP-API

Grober Aufbau der mobilen Seite (als Homescreen-Verknüpfung gedacht):

```text
+-----------------------------------+
|  Einkaufszettel sortieren         |
|                                   |
|  Karte: [ Einkaufszettel (Std) v ]|
|                                   |
|  Supermarkt wählen:               |
|  [       Rewe        ]   [x]      |
|  [       Aldi        ]   [x]      |
|  [        dm         ]   [x]      |
|                                   |
|  [ + Neuer Markt ]                |
|                                   |
|  Status: 14 Artikel für Rewe      |
|  sortiert. Gelernt: Backwaren ->  |
|  nach Obst & Gemüse.              |
+-----------------------------------+
```

- **Standardkarte:** Über `TRELLO_DEFAULT_CARD_ID` voreingestellt. Das Dropdown lädt optional die offenen Karten des konfigurierten Trello-Boards (`TRELLO_BOARD_ID`), sodass bei Bedarf eine andere Karte gewählt werden kann.
- **Märkte verwalten:**
  - *Hinzufügen:* Eingabe eines Marktnamens legt einen neuen Eintrag in `markets.yaml` an. *(Mein Vorschlag: Neue Märkte starten mit einer sinnvollen deutschen Standard-Abteilungsliste – z. B. Obst & Gemüse, Backwaren, Kühlregal, Fleisch & Wurst, Trockensortiment, Konserven & Gewürze, Tiefkühl, Getränke, Drogerie & Haushalt, Süßwaren & Snacks, Sonstiges –, damit das erste Sortieren sofort funktioniert und die Reihenfolge danach gelernt oder angepasst werden kann.)*
  - *Löschen:* Entfernt den Markt (nach kurzer Bestätigungsabfrage im Browser) aus `markets.yaml`.
- **HTTP-API:**
  - `GET /` – Mobile Web-Oberfläche.
  - `GET /api/markets` – Liste aller Märkte.
  - `POST /api/markets` – Neuen Markt anlegen.
  - `DELETE /api/markets/{market_id}` – Markt löschen.
  - `GET /api/cards` – Verfügbare Karten des Boards (mit Markierung der Standardkarte).
  - `POST /api/sort` – Sortiert eine Karte (`card_id` optional, Standard: `TRELLO_DEFAULT_CARD_ID`) nach dem gewählten `market_id`. Gibt eine kurze Zusammenfassung zurück (Anzahl sortierter Artikel, neu klassifizierte Artikel, gelernte Abteilungsänderungen).
- *(Mein Vorschlag für Sicherheit im Heimnetz/Reverse Proxy: Optionaler `APP_AUTH_TOKEN` per Env; wenn leer, ohne Login im Heimnetz/VPN nutzbar.)*

### 5.2 Trello-Sortierung & Sicherheitsprüfung

- Das Script liest **alle Checklisten** der Zielkarte über die Trello REST API (`GET /1/cards/{card_id}/checklists`) und sortiert **jede Checkliste einzeln** (keine Einträge wandern zwischen Checklisten).
- **Keine Unterscheidung zwischen abgehakt und offen:** Sowohl abgehakte (`complete`) als auch offene (`incomplete`) Einträge werden gemeinsam nach der Abteilungs-Wegführung des gewählten Marktes sortiert. Abgehakte Einträge werden ausdrücklich **nicht** ans Ende geschoben, und ihr `state` bleibt unverändert.
- **Sortierordnung innerhalb einer Abteilung:** *(Eigene Entscheidung: Stabile Sortierung – Artikel derselben Abteilung behalten ihre relative Reihenfolge zueinander, damit nichts unnötig springt. Artikel, die keiner Abteilung zugeordnet werden können, landen in „Sonstiges“ am Ende der Checkliste.)*
- **Sicherheitsfunktion gegen KI- und Sortierfehler:**
  - Vor jedem KI-/Sortierlauf merkt sich das Script pro Checkliste die exakte Menge aller Einträge (`(checkItem.id, checkItem.name, checkItem.state)`).
  - Nach dem KI-Lauf und der Berechnung der Zielreihenfolge prüft eine harte Validierung, dass die neue Liste **exakt dieselben Einträge** enthält (gleiche Anzahl, exakt identische `id`s, unveränderte Namen und Status, keine Duplikate, keine fehlenden oder erfundenen Elemente – ausschließlich die Reihenfolge darf sich unterscheiden).
  - Schlägt diese Prüfung fehl (oder liefert die KI ungültige Daten), wird **kein einziger Schreibzugriff an Trello** ausgeführt; die Liste bleibt komplett unverändert und die Oberfläche zeigt eine klare Fehlermeldung.
  - Erst nach bestandener Prüfung werden die aktualisierten `pos`-Werte an Trello gesendet (nur für Einträge, deren Position sich tatsächlich geändert hat).

### 5.3 KI-Zuordnung mit lokalem Cache (`agy -p`)

- Jeder Checklisten-Eintrag wird zunächst normalisiert (Kleinschreibung, Trimmen, Entfernen typischer Mengenangaben wie `2x`, `500g` – Originaltext in Trello bleibt unberührt) und in `/data/item_cache.yaml` nachgeschlagen.
- *(Eigene Entscheidung für unterschiedliche Abteilungsnamen pro Markt, z. B. Rewe vs. dm):* `item_cache.yaml` besitzt zwei Bereiche: `defaults` (globale Zuordnung `artikel -> abteilung`) und `market_overrides` (optional pro `market_id`). Beim Nachschlagen für einen Markt gilt:
  1. Zuerst `market_overrides[market_id]`, sofern vorhanden und in der Abteilungsliste des Marktes gültig.
  2. Sonst `defaults`, sofern die hinterlegte Abteilung in der `departments`-Liste dieses Marktes existiert.
  3. Andernfalls gilt der Artikel für diesen Markt als unbekannt und wird klassifiziert.
- Alle unbekannten Artikel werden **gebündelt in einem einzigen** `agy -p`-Aufruf klassifiziert. Der Prompt erhält die Abteilungsliste des gewählten Marktes sowie die Liste der neuen Artikel.
- **Verifizierter `agy -p`-CLI-Vertrag:**
  - Aufruf als Subprozess: `agy -p "<prompt>" --output-format json --json-schema '<schema>' --disable-slash-commands --no-server --print-timeout <N>s` sowie optional `--model <AGY_MODEL>` und `--effort <AGY_EFFORT>` (Standard: `low` für geringe Latenz).
  - Stdout liefert ein JSON-Envelope-Objekt (`{"status": "SUCCESS", "structured_output": {...}, "response": "..."}`). Der Parser prüft `status == "SUCCESS"` und liest das schema-validierte Ergebnis direkt aus `structured_output`.
- Neue Zuordnungen werden in `item_cache.yaml` gespeichert (in `defaults`, sofern dort noch kein Eintrag existiert; andernfalls in `market_overrides[market_id]`, wenn der Markt eine andere Abteilungsstruktur hat) und können dort jederzeit manuell überschrieben werden.

### 5.4 KI-Lernfunktion für die Abteilungsreihenfolge

- Nach jedem Sortierlauf wird in `/data/snapshots.yaml` pro `(card_id, checklist_id)` festgehalten: `market_id` sowie die geordnete Liste aller Checklisten-Einträge (`id`, `name`, `department`).
- **Erkennung: Neu erstellte Checkliste vs. manuelle Verschiebung:**
  - *Neue Checkliste auf der Karte:* Jede Checkliste in Trello besitzt eine eindeutige `checklist_id`. Zu einer neu erstellten Checkliste existiert noch kein Snapshot → kein Lernen.
  - *Gleiche Checkliste geleert und komplett neu befüllt:* Auch jeder Checklisten-Eintrag besitzt eine eindeutige `checkItem.id` (selbst ein neu eingetipptes „Milch“ bekommt eine neue ID). Das System bildet die Schnittmenge der `checkItem.id`s aus dem letzten Snapshot und der aktuellen Checkliste. Sind **weniger als 2 gemeinsame IDs** vorhanden, oder hat sich deren relative Reihenfolge zueinander nicht verändert, wird **keine** Verschiebung erkannt → kein Lernen.
- Ist `ENABLE_AI_LEARNING=true`, prüft das Script **vor** dem nächsten Sortieren über alle Checklisten der Karte:
  1. Existiert für diese `(card_id, checklist_id)` ein Snapshot **für denselben Markt**? (Bei einem anderen Markt wird das Lernen übersprungen, damit ein Marktwechsel nichts verfälscht.)
  2. Wir vergleichen die aktuelle Reihenfolge der Einträge in Trello mit dem Snapshot – beschränkt auf die `checkItem.id`s, die bereits im Snapshot vorkamen (neu hinzugefügte Einträge werden für die Bewegungserkennung ignoriert).
  3. Nur wenn mindestens 2 gemeinsame IDs existieren und sich deren relative Reihenfolge verändert hat (echte manuelle Verschiebung), ermittelt das Script für die verschobenen Einträge deren neue Nachbarn (Eintrag davor und danach inkl. deren Abteilungen) und übergibt alle erkannten Verschiebungen gebündelt zusammen mit der aktuellen Abteilungsreihenfolge des Marktes an `agy -p` (strukturierte JSON-Ausgabe).
  4. **Sicherheitsprüfung für die gelernte Reihenfolge:** Die von `agy -p` zurückgegebene Abteilungsliste muss **exakt dieselben Abteilungen** enthalten wie vorher (gleiche Menge, keine gelöschten, duplizierten oder erfundenen Abteilungen). Bei jeder Abweichung wird das Update verworfen und `markets.yaml` bleibt unverändert.
  5. Bei bestandener Prüfung wird die neue Reihenfolge in `markets.yaml` gespeichert und direkt für die anschließende Sortierung verwendet.
- Ist `ENABLE_AI_LEARNING=false`, entfällt dieser gesamte Schritt; es wird ausschließlich gemäß `markets.yaml` sortiert.

### 5.5 Datenablage (YAML in `/data`)

- `/data/markets.yaml`: Enthält alle Märkte (`id`, `name`, geordnete Liste `departments`).
- `/data/item_cache.yaml`: Enthält `defaults` (globale Zuordnung normalisierter Artikelnamen zu Abteilungen) und `market_overrides` (optionale marktspezifische Überschreibungen) – beides direkt manuell editierbar.
- `/data/snapshots.yaml`: Technischer Zustand des jeweils letzten Sortierlaufs pro `(card_id, checklist_id)` für die Bewegungserkennung.

### 5.6 Konfiguration (`.env`) & Docker-only Betrieb

- Umgebungsvariablen:
  - `TRELLO_API_KEY`, `TRELLO_TOKEN`
  - `TRELLO_DEFAULT_CARD_ID`, `TRELLO_BOARD_ID` (optional, für das Karten-Dropdown)
  - `ENABLE_AI_LEARNING` (`true`/`false`, Standard: `true`)
  - `AGY_TIMEOUT_SECONDS` (Standard: `60`), `AGY_EFFORT` (Standard: `low`), optional `AGY_MODEL`
  - `AGY_CONFIG_DIR` (Host-Pfad zum `.gemini`-Verzeichnis, Standard: `~/.gemini`)
  - `APP_AUTH_TOKEN` (optional)
- Docker-Setup:
  - `Dockerfile`: **Debian/glibc-basiertes Python-Image** (z. B. `python:3.12-slim`, **kein** Alpine/musl, da `/usr/local/bin/agy` eine glibc-gelinkte x86_64-Binary ohne weitere externe Laufzeitabhängigkeiten ist) mit FastAPI/Uvicorn, PyYAML, httpx und pytest.
  - `docker-compose.yml` für den Server-Betrieb:
    - Volume `./data:/data`
    - Read-only-Mount `/usr/local/bin/agy:/usr/local/bin/agy:ro`
    - **Gezielte Auth-Mounts statt ganzem `~/.gemini`-Ordner:** Es werden ausschließlich die für die Authentifizierung nötigen Dateien gemountet (insbesondere `${AGY_CONFIG_DIR:-~/.gemini}/antigravity-cli/antigravity-oauth-token` sowie bei Bedarf `oauth_creds.json` / `google_accounts.json`). Alle laufzeitgenerierten Daten von `agy` (`conversations/`, `brain/`, `history.jsonl`, Logs, Datenbanken) bleiben vollständig im isolierten Container-Dateisystem und verpesten nicht die lokalen `agy`-Sessions auf dem Host.
  - Test-Ausführung ausschließlich im Container (z. B. `docker compose run --rm app pytest`), wobei Trello-API und `agy -p` in den Tests gemockt werden.

## 6. Was dem Builder überlassen bleibt

- Konkrete Modul- und Paketstruktur innerhalb des Python-Projekts.
- Exaktes visuelles Design / CSS der mobilen Oberfläche (solange sie gut per Daumen auf dem Smartphone bedienbar ist).
- Genaue Prompt-Texte, JSON-Schemas und Fehlerbehandlung/Fallbacks für `agy -p` (z. B. wenn `agy` ein Timeout hat oder eine ungültige Abteilung zurückgibt).
- Konkrete Normalisierungsregeln für Mengenangaben beim Cache-Lookup.
- Konkrete Strategie für parallele/sequentielle Trello-`PUT`-Requests inkl. Rate-Limit-Schonung.
