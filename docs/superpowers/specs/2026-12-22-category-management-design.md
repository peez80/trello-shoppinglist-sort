# Kategorieverwaltung pro Markt & Standard-Vorlage – Design

**Datum:** 2026-12-22  
**Umfang:** Kleines Feature (Backend-API, YAML-Persistenz, Sortierverhalten, Frontend-Ansicht, Tests)

## Ziel & Motivation

Märkte, ihre Kategorien (Laufroute) sowie die Standard-Kategorien für neue Märkte sollen direkt in der Web-Oberfläche gepflegt werden können (hinzufügen, umbenennen, neu ordnen, entfernen), ohne dafür YAML-Dateien von Hand zu bearbeiten oder Überschriften in Trello umzubauen. Zusätzlich sollen sich gelernte Produkt-Overrides pro Markt (sowie die gemeinsamen Standard-Produktzuordnungen) gezielt zurücksetzen lassen.

Gleichzeitig wird das Verhalten bei Kategorie-Änderungen vereinfacht: Strukturänderungen (Hinzufügen, Umbenennen, Entfernen) lösen keine automatische komplette Neuklassifizierung aller Checklisten-Artikel mehr aus – weder über Trello-Überschriften noch über die Kategorieverwaltung. Nur noch Artikel, deren bisherige Kategorie im Markt nicht mehr existiert, werden beim nächsten Sortieren per KI neu eingeordnet.

## Ziele, Nicht-Ziele & Anti-Ziele

**Ziele:**
- Unauffälliger, kleiner Link ganz unten auf der Hauptseite zum Öffnen der Kategorieverwaltung.
- Dropdown oben in der Verwaltung (analog zur Trello-Karten-Auswahl) mit **„Standard (neue Märkte)“** und allen angelegten Märkten.
- Bearbeitung der Kategorienliste darunter: hinzufügen, umbenennen, neu ordnen (`↑`/`↓`), entfernen – gebündelt über **„Änderungen speichern“** und **„Verwerfen“**.
- Button zum Entfernen aller Produkt-Overrides des gewählten Marktes (mit Anzeige der aktuellen Anzahl und Bestätigungsdialog); bei „Standard“ entsprechend zum Zurücksetzen der gemeinsamen Standard-Produktzuordnungen.
- Persistente, bearbeitbare Standard-Kategorien für neu angelegte Märkte.
- Einheitliches Verhalten zwischen Trello-Überschriften und Kategorieverwaltung: Beim Entfernen oder Umbenennen einer Markt-Kategorie werden Markt-Overrides auf den alten Namen gelöscht; keine erzwungene Neuklassifizierung unveränderter Kategorien.
- Änderungen aus der Kategorieverwaltung werden beim nächsten Sortieren zuverlässig nach Trello übernommen und nicht von dort noch vorhandenen alten Überschriften überschrieben.

**Nicht-Ziele:**
- Bearbeiten oder Löschen einzelner Produkt-Overrides.
- Drag-and-Drop-Sortierung (touch-freundliche `↑`/`↓`-Buttons genügen).
- Sofortiges Synchronisieren der Trello-Karte bereits beim Klick auf „Speichern“ (Trello wird erst beim nächsten Sortieren aktualisiert).

**Anti-Ziele:**
- Alte Trello-Überschriften dürfen nach einer Bearbeitung in der Kategorieverwaltung nicht die neue Reihenfolge zurückdrehen oder gelöschte Kategorien wieder anlegen.
- Leere Kategorienlisten oder doppelte Kategorienamen (unabhängig von Groß-/Kleinschreibung).
- Überladene Hauptseite (die Sortier-Ansicht bleibt so schlicht wie bisher).

## Betrachtete Ansätze

1. **Eigene Ansicht auf derselben Seite + explizites „Speichern“ (Gewählt):**  
   Der kleine Link ganz unten blendet die Sortier-Ansicht aus und zeigt die Kategorieverwaltung mit *„← Zurück“*-Link. Änderungen an der Liste werden lokal gesammelt und atomar beim Klick auf „Änderungen speichern“ übertragen.  
   *Warum gewählt:* Hält die mobile Hauptseite aufgeräumt, bündelt mehrere Umstellungen in einem Schritt und verhindert versehentliches sofortiges Löschen inkl. Overrides.
2. **Aufklappbarer Bereich unten auf der Hauptseite + Sofort-Speichern (Verworfen):**  
   Kein „Speichern“-Klick nötig, aber auf dem Handy wird die Seite lang und jedes versehentliche Antippen von `×` löscht sofort dauerhaft.

## Entschiedenes Verhalten & Architektur

### 1. Sortier- & Klassifizierungsverhalten (Trello & Kategorieverwaltung)
- `SortService.sort_card` erzwingt bei `reconcile.categories_changed` **keine** komplette Neuklassifizierung mehr (`force_reclassify` entfällt).
- Stattdessen greift durchgehend `lookup_item_department`:
  - Artikel, deren Override oder Standard-Kategorie im Markt noch existiert, behalten ihre Zuordnung ohne KI-Aufruf.
  - Artikel, deren bisherige Kategorie entfernt oder umbenannt wurde (oder die neu sind), liefern `None` und werden per KI gegen die aktuelle Kategorienliste klassifiziert.
- Beim Speichern geänderter Markt-Kategorien über die Kategorieverwaltung:
  - Alle `market_overrides[market_id]`, deren Zielkategorie nicht mehr in der neuen Liste vorkommt (entfernt oder umbenannt), werden sofort aus `item_cache.yaml` entfernt.
  - Alle bestehenden Snapshots dieses Marktes in `snapshots.yaml` werden als „UI-aktualisiert“ markiert (`market_id="__ui_updated__"`, leere `items` und `headers`). Beim nächsten Sortieren jeder betroffenen Karte erkennt `reconcile_market_from_headers` dies wie einen Marktwechsel (`snapshot.market_id != market.id`), überspringt die Trello-Header-Übernahme sowie das KI-Lernen einmalig, schreibt die neuen Kategorien sauber nach Trello und legt danach wieder einen regulären Snapshot an.

### 2. Standard-Kategorien & Cache-Reset (unsere Festlegungen)
- `data/markets.yaml` unterstützt ein optionales Top-Level-Feld `default_departments`. Fehlt es, greift als Fallback weiterhin `DEFAULT_DEPARTMENTS` (vollständig rückwärtskompatibel).
- `create_market` verwendet `get_default_departments()`. Änderungen an den Standard-Kategorien wirken sich nur auf **neu angelegte** Märkte aus; bestehende Märkte und `item_cache.defaults` bleiben beim reinen Bearbeiten der Standard-Kategorien unangetastet.
- Produkt-Overrides entfernen:
  - Für einen Markt: löscht `item_cache.market_overrides[market_id]` (gemeinsame `defaults` bleiben erhalten).
  - Für „Standard“: leert `item_cache.defaults` (marktspezifische `market_overrides` bleiben erhalten).

### 3. Validierung & API-Schnittstelle
Alle neuen Endpunkte liegen unter `/api` und nutzen die bestehende `require_auth`-Authentifizierung:
- `GET /api/default-departments` → `{"departments": list[str]}`
- `PUT /api/default-departments` → validiert und speichert `default_departments` in `markets.yaml`.
- `PUT /api/markets/{market_id}/departments` → validiert und speichert `departments` für den Markt, bereinigt verwaiste `market_overrides[market_id]`, invalidiert bestehende Snapshots für `market_id` und liefert den aktualisierten `Market` plus `removed_overrides`.
- `GET /api/cache/summary` → liefert `{"defaults_count": int, "market_override_counts": dict[str, int]}` für die Zähleranzeige im Reset-Button.
- `DELETE /api/markets/{market_id}/overrides` → entfernt alle Produkt-Overrides für `market_id`, liefert `{"market_id": str, "removed_count": int}`.
- `DELETE /api/cache/defaults` → entfernt alle Einträge aus `item_cache.defaults`, liefert `{"removed_count": int}`.

Validierungsregeln für `departments` (bei Markt und Standard):
- Mindestens 1 Kategorie erforderlich.
- Leerzeichen werden getrimmt; leere Namen, Namen > 80 Zeichen oder Namen, die mit `---` beginnen (Trello-Header-Syntax), werden mit `400 Bad Request` abgewiesen.
- Doppelte Namen (case-insensitive) werden mit `400 Bad Request` abgewiesen.

### 4. Frontend (`app/static/index.html`)
- Unterhalb der Markt-Karte ein kleiner, zurückhaltender Link **„Kategorien verwalten“**.
- Öffnet die Verwaltungsansicht (Hauptansicht wird ausgeblendet) mit *„← Zurück“*-Button oben.
- Dropdown zur Auswahl: `Standard (neue Märkte)` + alle Märkte. Bei ungespeicherten Änderungen erfolgt vor einem Wechsel oder Zurückgehen eine kurze Sicherheitsabfrage.
- Kategorienliste: pro Zeile ein Textfeld zum Umbenennen, `↑`-/`↓`-Buttons zum Verschieben (am Rand deaktiviert) und `×`-Button zum Entfernen (deaktiviert, wenn nur noch 1 Kategorie übrig ist).
- Darunter Eingabefeld + `+`-Button zum Hinzufügen einer neuen Kategorie, gefolgt von **„Änderungen speichern“** und **„Verwerfen“**.
- Darunter ein getrennter Bereich für Produkt-Overrides mit Zähler und Reset-Button (mit `window.confirm`-Bestätigung; deaktiviert bei 0 Einträgen).
- Nutzt bestehende CSS-Variablen, Dark Mode, Feedback-Banner und mobile Touch-Größen.

## Offen für die Umsetzung
- Feinschliff bei den deutschen UI-Texten und Abständen innerhalb der bestehenden Designsprache von `index.html`.
- Ergänzung und Anpassung der bestehenden Tests (insbesondere für das geänderte `force_reclassify`-Verhalten in `test_sort_service.py` sowie neue Unit- und API-Tests für Storage, Snapshot-Invalidierung und die neuen Endpunkte).
