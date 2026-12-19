# Trello Einkaufszettel Sorter

Schlanke Web-App (FastAPI + mobile Web-UI ohne CDN-Abhängigkeiten), um Trello-Checklisten passend zur Laufroute des jeweiligen Supermarkts zu sortieren. Betrieb und Tests laufen vollständig über Docker.

## Voraussetzungen

- Docker & Docker Compose
- Trello-Konto mit API Key und Token
- Authentifizierte `agy`-OAuth-Tokendatei auf dem Host (Standard: `~/.gemini/antigravity-cli/antigravity-oauth-token`); die `agy`-CLI selbst wird direkt im Docker-Image installiert

## 1. `.env` konfigurieren

Beispielkonfiguration kopieren:

```bash
cp .env.example .env
```

Wichtige Variablen in `.env`:

- `TRELLO_API_KEY`: Im **Trello Power-Up Admin Portal** (`https://trello.com/power-ups/admin`) ein neues Power-Up erstellen und dort unter *API Key* den Schlüssel generieren.
- `TRELLO_TOKEN`: Auf derselben Seite neben dem API Key über den Link *Token* generieren (Berechtigung für Lesen/Schreiben der gewünschten Boards bestätigen).
- `TRELLO_DEFAULT_CARD_ID`: ID der Standard-Einkaufsliste (z. B. am Ende von `https://trello.com/c/<ID>.json` im Feld `"id"`).
- `TRELLO_BOARD_ID` *(optional)*: Wenn gesetzt, bietet das Dropdown in der Web-UI alle offenen Karten des Boards zur Auswahl an; andernfalls wird nur `TRELLO_DEFAULT_CARD_ID` angezeigt.
- `APP_AUTH_TOKEN` *(optional)*: Schützt alle `/api/*`-Endpunkte per `Authorization: Bearer <token>` oder `X-Auth-Token: <token>`.
- `ENABLE_AI_LEARNING` *(Standard: `true`)*: Lernt aus manuellen Umsortierungen in Trello die Abteilungsreihenfolge pro Markt.
- `AGY_AUTH_TOKEN_FILE`: Pfad auf dem Host zur `agy`-OAuth-Tokendatei (`antigravity-oauth-token`), die isoliert in den Container gemountet wird (lokale Host-Sessions bleiben sauber). Die `agy`-CLI wird direkt beim Docker-Build installiert.

> `.env` niemals committen.

## 2. Starten

```bash
docker compose up -d --build
```

Danach ist die mobile Web-UI im LAN unter `http://<host-ip>:8000/` erreichbar (Port anpassbar über `APP_PORT`).

- Bei gesetztem `APP_AUTH_TOKEN` einmalig `http://<host-ip>:8000/?token=<APP_AUTH_TOKEN>` öffnen – das Token wird im Browser gespeichert und automatisch aus der Adresszeile entfernt (oder bei einem `401` abgefragt).
- Auf dem Smartphone kann die Seite über *Zum Home-Bildschirm* als App-Icon abgelegt werden.

## 3. Tests ausführen

Alle Tests laufen isoliert im Docker-Container:

```bash
docker compose build && docker compose run --rm --no-deps app pytest -v
```

## 4. Daten manuell bearbeiten (`./data`)

Die App speichert alle Konfigurationen als lesbares UTF-8-YAML im gemounteten Ordner `./data`:

- `data/markets.yaml`: Enthält alle Märkte und deren `departments`-Reihenfolge. Änderungen sind nach dem Speichern sofort beim nächsten Sortierlauf aktiv.
- `data/item_cache.yaml`: Zuordnung normalisierter Artikelnamen zu Abteilungen unter `defaults` sowie marktspezifische Abweichungen unter `market_overrides.<market_id>`.
- `data/snapshots.yaml`: Letzter sortierter Zustand pro Karte/Checkliste für die Erkennung manueller Umsortierungen (kann bei Bedarf geleert werden, um das Routenlernen zurückzusetzen).

## API-Übersicht

- `GET /` – Mobile Web-UI
- `GET /health` – Healthcheck (`{"status": "ok"}`)
- `GET /api/markets` – Märkte auflisten
- `POST /api/markets` – Neuen Markt anlegen (`{"name": "Rewe"}`)
- `DELETE /api/markets/{market_id}` – Markt löschen
- `GET /api/cards` – Verfügbare Trello-Karten inkl. `default_card_id`
- `POST /api/sort` – Checklisten sortieren (`{"market_id": "rewe", "card_id": null}`)
