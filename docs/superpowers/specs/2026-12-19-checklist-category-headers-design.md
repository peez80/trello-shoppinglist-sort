# Design: Kategorie-Überschriften (`--- <Kategorie>`) & Dynamische Abteilungen in Trello-Checklisten

## 1. Ziel & Motivation

Beim Einkaufen mit Trello-Checklisten fehlt bisher eine visuelle Trennung zwischen den einzelnen Supermarkt-Abteilungen. Gleichzeitig müssen Änderungen an den Abteilungen eines Marktes (z. B. das Aufteilen von „Obst & Gemüse“ in „Obst“ und „Gemüse“) bisher manuell in `data/markets.yaml` gepflegt werden.

Mit dieser Erweiterung soll:
1. Über jeder aktiven Kategorie in der Trello-Checkliste automatisch eine Überschrift im Format `--- <Kategorie>` stehen, um beim Einkaufen sofort Überblick zu haben.
2. Der Benutzer direkt in Trello eigene `--- <Name>`-Einträge anlegen, umbenennen, verschieben oder entfernen können – und das System diese Änderungen beim Sortieren automatisch für den aktuell gewählten Markt übernimmt.

### Ziele
- `--- <Kategorie>`-Überschriften über allen aktiven (nicht-leeren) Kategorien jeder sortierten Checkliste.
- Erkennung neuer `--- <Name>`-Einträge als neue Abteilung im gewählten Markt an der gewünschten Laufweg-Position.
- Erkennung umbenannter und gelöschter `--- <Kategorie>`-Einträge über den Snapshot-Vergleich (inkl. KI-Neuklassifizierung betroffener Artikel bei Löschung).
- Deterministische Aktualisierung der Abteilungsreihenfolge, wenn `--- <Kategorie>`-Überschriften in Trello verschoben werden.
- Lernen von Artikel-Zuordnungen als Markt-Override, wenn ein bestehender Artikel in Trello unter eine andere `--- <Kategorie>`-Überschrift geschoben wird.
- Beibehaltung der strikten Nicht-Destruktivität für alle echten Einkaufsartikel.

### Nicht-Ziele
- Keine neue Web-UI zur Abteilungsverwaltung (Pflege erfolgt direkt in Trello oder weiterhin in `data/markets.yaml`).
- Keine automatische Übertragung von Abteilungsänderungen auf andere Märkte (Änderungen bleiben strikt auf den gewählten Markt begrenzt).
- Keine Anzeige leerer `--- <Kategorie>`-Überschriften auf der Checkliste.

### Anti-Ziele
- Kein Löschen, Umbenennen oder Verändern des Abhak-Status echter Einkaufsartikel.
- Kein versehentliches Entfernen ausgeblendeter (inaktiver) Marktabteilungen, nur weil sie auf dem letzten Einkaufszettel nicht vorkamen.
- Keine Fehlzuordnung neu hinzugefügter Artikel (die Trello standardmäßig ganz unten unter der letzten Überschrift anhängt) zur letzten Kategorie.

---

## 2. Betrachtete Ansätze

### Ansatz 1: In-Place Header-Sync + deterministische Struktur-Erkennung *(gewählt)*
Bestehende `--- <Kategorie>`-Einträge in Trello behalten ihre Item-ID und werden beim Sortieren nur verschoben; nur fehlende aktive Überschriften werden neu angelegt und leer gewordene bzw. doppelte gelöscht. Ergänzungen, Umbenennungen, Löschungen, Verschiebungen von Überschriften sowie umgehängte Artikel werden deterministisch im Code gegen den letzten Snapshot ausgewertet.
- **Vorteile:** Schnell, vollständig vorhersagbar, minimale Trello-API-Aufrufe, keine unnötigen KI-Aufrufe.
- **Nachteile:** Etwas mehr Diff-Logik im Sorter und ein erweitertes Snapshot-Format.

### Ansatz 2: Header-Rebuild + KI-gestützte Auswertung *(verworfen)*
Die KI (`agy`) interpretiert die gesamte Checkliste inkl. Überschriften und bestimmt Änderungen an Abteilungen und Zuordnungen; beim Schreiben werden alle alten `--- …`-Zeilen gelöscht und neu angelegt.
- **Abwägung:** Weniger eigene Diff-Logik, aber deutlich mehr Trello-API-Aufrufe pro Sortierlauf, höhere Latenz durch KI-Aufrufe und geringere Vorhersagbarkeit bei exakten Umbenennungen und Verschiebungen.

---

## 3. Verhalten & Fachliches Design

### 3.1 Erkennung & Format von Überschriften
- **Erkennung (Eingabe):** Ein Checklisten-Eintrag gilt als Kategorie-Überschrift, wenn sein getrimmter Name dem Muster `^---\s*(.+?)\s*$` entspricht (nicht-leerer Kategoriename nach `---`). Dadurch werden auch Eingaben wie `---Obst` oder `---  Obst ` tolerant erkannt. Ein alleinstehendes `---` ohne Text wird *nicht* als Überschrift behandelt.
- **Kanonisches Format (Ausgabe):** Vom System angelegte (oder normalisierte) Überschriften haben das Format `--- <Kategorie> ------------` und bleiben im Status `incomplete`. Beim Einlesen werden optionale abschließende Striche (`--- <Kategorie> ---` / `--- <Kategorie> ------------`) automatisch entfernt, sodass sowohl eigene Kurz-Eingaben (`--- Obst`) als auch formatierte Überschriften erkannt werden.
- **Groß-/Kleinschreibung:** Der Abgleich eines geparsten Überschriftennamens gegen `market.departments` erfolgt case-insensitiv, um Duplikate wie „Obst“ und „obst“ zu vermeiden (die bestehende Schreibweise im Markt bleibt maßgeblich, außer bei einer expliziten Umbenennung derselben Header-ID).
- **Doppelte Überschriften:** Existieren auf derselben Checkliste versehentlich zwei Überschriften für dieselbe Kategorie, wird die erste (nach `pos`) behalten, Artikel unter beiden derselben Kategorie zugerechnet und die doppelte Überschrift beim Sync entfernt.

Beispiel einer sortierten Checkliste in Trello:
```text
☐ --- Obst
☐ 2 birnen
☐ Ananas
☐ --- Gemüse
☐ Zwiebeln
☐ Paprika
☐ --- Kühlregal
☐ 1000g Raclette Käse
```

### 3.2 Snapshot-Erweiterung (`models.py`, `storage.py`)
- `ChecklistSnapshot` wird abwärtskompatibel um `headers: list[SnapshotHeader] = Field(default_factory=list)` erweitert, wobei `SnapshotHeader` aus `id: str` und `department: str` besteht.
- `SnapshotItem` speichert weiterhin ausschließlich echte Einkaufsartikel (`id`, `name`, `department`).
- Bestehende `snapshots.yaml`-Dateien ohne `headers`-Feld laden fehlerfrei mit leerer Liste.

### 3.3 Deterministische Struktur-Auswertung (vor Klassifizierung & Sortierung)
Alle erkannten Abteilungs- und Zuordnungsänderungen gelten ausschließlich für den aktuell gewählten Markt (`market_id`).

1. **Umbenennungen erkennen** *(nur wenn Snapshot für denselben `market_id` vorliegt)*:
   - Existiert eine `SnapshotHeader.id` weiterhin als Überschrift auf der Checkliste, aber mit neuem geparstem Namen (`old_dept -> new_dept`):
     - Falls `new_dept` noch nicht als andere Abteilung im Markt existiert, wird `old_dept` in `market.departments` an derselben Stelle durch `new_dept` ersetzt.
     - *(Eigene Festlegung — Zusammenführen bei bestehendem Zielnamen):* Falls `new_dept` bereits als andere Abteilung in `market.departments` existiert, werden beide Abteilungen zusammengeführt: `old_dept` wird aus `market.departments` entfernt (sofern kein anderer Header auf der Karte `old_dept` noch verwendet), und doppelte Header für `new_dept` werden beim Sync bereinigt.
     - In beiden Fällen werden Markt-Overrides in `item_cache.yaml` für `market.id`, die auf `old_dept` zeigten, auf `new_dept` umgeschrieben; Artikel aus dem Snapshot, die unter `old_dept` standen und weiterhin unter dieser umbenannten Überschrift liegen, werden per Markt-Override auf `new_dept` gesetzt (keine unnötige KI-Neuklassifizierung).

2. **Neue Abteilungen erkennen** *(nur ohne vorherigen Snapshot oder bei gleichem `market_id`)*:
   - **Marktwechsel (`snapshot.market_id != market.id`):** Es werden **keine** `--- …`-Überschriften als neue Abteilungen in den gewählten Markt übernommen. Beim Marktwechsel wird die Checkliste einfach in die bestehenden Abteilungen des neu gewählten Marktes sortiert (passende vorhandene Header werden wiederverwendet, nicht passende alte Header entfernt und fehlende aktive Header angelegt).
   - **Ohne Marktwechsel (`snapshot is None` oder `snapshot.market_id == market.id`):** Jede Überschrift auf einer Checkliste, deren Name noch nicht (case-insensitiv) in `market.departments` vorkommt, wird in `market.departments` aufgenommen.
   - **Einfügeposition:** Unmittelbar nach der unmittelbar vorhergehenden bekannten Überschrift auf derselben Checkliste; falls keine vorhergeht, unmittelbar vor der nächstfolgenden bekannten Überschrift; falls es keine bekannte Nachbar-Überschrift gibt, am Ende (vor `Sonstiges`, sofern vorhanden).

3. **Gelöschte Abteilungen erkennen** *(nur wenn Snapshot für denselben `market_id` vorliegt)*:
   - War ein `SnapshotHeader` (`id`, `department`) im letzten Snapshot derselben Checkliste vorhanden, existiert aber nun auf *keiner* Checkliste der Karte mehr (weder per ID noch per Name, und wurde nicht umbenannt), gilt diese Abteilung als vom Benutzer entfernt.
   - Sie wird aus `market.departments` gelöscht (Schutzregel: es bleibt immer mindestens eine Abteilung erhalten; falls alle gelöscht würden, bleibt `Sonstiges` bestehen).
   - Veraltete Einträge in `item_cache.yaml` unter `market_overrides[market.id]`, die auf die entfernte Abteilung zeigen, werden entfernt.
   - Da `lookup_item_department` Cache-Einträge ignoriert, deren Abteilung nicht mehr in `market.departments` steht, werden betroffene Artikel automatisch als unbekannt erkannt und per KI neu auf die aktuellen Abteilungen (z. B. `Obst` und `Gemüse`) verteilt.
   - **Wichtig:** Abteilungen, die im letzten Snapshot gar nicht als Überschrift angezeigt wurden (weil sie leer waren), werden *nicht* als gelöscht betrachtet und bleiben im Markt erhalten.

4. **Verschobene Überschriften (Laufweg-Reihenfolge)** *(wenn Snapshot für denselben `market_id` vorliegt)*:
   - Die Reihenfolge der bekannten Überschriften auf der Checkliste wird mit ihrer bisherigen relativen Reihenfolge in `market.departments` verglichen.
   - Hat sich die relative Reihenfolge geändert, werden genau diese sichtbaren Abteilungen an ihren bisherigen Slot-Positionen in `market.departments` entsprechend umgeordnet; unsichtbare (inaktive) Abteilungen behalten ihre Position dazwischen.
   - Bei mehreren Checklisten auf einer Karte werden die beobachteten Reihenfolgen nacheinander konsistent angewendet.

5. **Artikel unter andere Überschrift verschoben** *(wenn Snapshot für denselben `market_id` vorliegt)*:
   - Für jeden echten Einkaufsartikel auf der Checkliste wird die unmittelbar über ihm stehende Überschrift (`observed_section`) bestimmt (oder `None`, falls über der ersten Überschrift).
   - **Nur für bereits im Snapshot bekannte Artikel:** Unterscheidet sich `observed_section` (sofern nicht `None`) von `snapshot_item.department`, hat der Benutzer den Artikel bewusst in eine andere Kategorie gezogen. Diese Zuordnung wird über `record_item_department` für den Markt im Cache gespeichert (als Markt-Override, falls ein abweichender Default existiert, sonst als Default).
   - *(Eigene Festlegung — Zusammenspiel mit gelöschter Überschrift aus Schritt 3):* Wurde `snapshot_item.department` gerade in Schritt 3 gelöscht (z. B. `--- Obst & Gemüse` entfernt), rutschen die darunter liegenden Artikel automatisch unter die vorherige Überschrift (z. B. `--- Backwaren`). Schritt 5 lernt für diese Artikel **nur dann** die `observed_section`, wenn es sich um eine in Schritt 2 *neu angelegte* Überschrift handelt (z. B. `--- Obst` oder `--- Gemüse`). Rutschen sie hingegen unter eine bereits zuvor vorhandene Überschrift, wird Schritt 5 für sie übersprungen, sodass die KI sie sauber neu klassifiziert.
   - **Neu hinzugefügte Artikel (nicht im Snapshot):** Werden *nicht* blind der darüber stehenden Überschrift zugeordnet (da Trello neue Einträge standardmäßig ganz unten unter der letzten Überschrift anfügt), sondern regulär über Cache bzw. KI gegen die bereits aktualisierte `market.departments`-Liste klassifiziert.

6. **Zusammenspiel mit bisherigem KI-Route-Learning (`ENABLE_AI_LEARNING`)**:
   - Sobald eine Checkliste im Snapshot bereits Überschriften hatte (`snapshot.headers` nicht leer), übernimmt die deterministische Header-Auswertung sowohl Abteilungsreihenfolge als auch Artikel-Umhängungen; `agy.learn_department_order` wird für diese Checkliste nicht zusätzlich ausgelöst.
   - Für Legacy-Snapshots ohne Überschriften bleibt das bestehende `detect_moved_items` + `agy.learn_department_order` als Fallback erhalten.

### 3.4 Aktive Kategorien, Sortierung & Trello-Sync
- **Aktive Kategorien:** Nach der Klassifizierung aller echten Artikel werden nur die Abteilungen berücksichtigt, die mindestens einen echten Artikel auf der jeweiligen Checkliste enthalten (in der Reihenfolge von `effective_market.departments`, unbekannte/Fallback-Artikel unter `Sonstiges`).
- **In-Place Header-Sync:**
  - Für jede aktive Abteilung wird ein vorhandener Header-Eintrag derselben Checkliste wiederverwendet (ID bleibt erhalten; weicht der Text vom kanonischen `--- <Kategorie>` ab, wird der Name aktualisiert).
  - Fehlt ein Header für eine aktive Abteilung, wird er per `POST /checklists/{checklist_id}/checkItems` neu angelegt.
  - Überschriften auf der Checkliste, deren Abteilung 0 Artikel enthält (oder doppelte Überschriften), werden per `DELETE /checklists/{checklist_id}/checkItems/{check_item_id}` gelöscht. (Eine neu angelegte, aber noch leere Abteilung bleibt dabei in `markets.yaml` gespeichert.)
- **Sortierreihenfolge:** Je aktiver Abteilung steht zuerst der `--- <Kategorie>`-Header, direkt gefolgt von allen Artikeln dieser Abteilung in ihrer bisherigen relativen `pos`-Reihenfolge (abgehakte und offene Artikel bleiben wie bisher zusammen).
- **Sicherheitsprüfung (`validate_sort_integrity`):**
  - Prüft weiterhin strikt für alle **echten Einkaufsartikel**, dass Anzahl, IDs, Namen und Abhak-Status exakt unverändert bleiben.
  - Zusätzliche Header-Sicherheitsprüfung: Kein zu löschender Eintrag darf ein echter Einkaufsartikel sein (nur erkannte `--- …`-Header), und jeder neu anzulegende Eintrag muss mit `--- ` beginnen.
- **Trello-API (`trello_client.py`):**
  - Neu: `create_check_item(checklist_id, name, pos)` (`POST /checklists/{id}/checkItems`)
  - Neu: `delete_check_item(checklist_id, check_item_id)` (`DELETE /checklists/{id}/checkItems/{item_id}`)
  - Erweitert: `update_check_item_pos` (oder `update_check_item`) unterstützt optional das Normalisieren des Namens (`name`) für Header-Einträge.
- **Fehlerbehandlung & Persistenz:**
  - Aktualisierte `markets.yaml` und `item_cache.yaml` werden vor den Trello-Schreibzugriffen atomar gespeichert.
  - Schlägt ein Trello-Schreibzugriff fehl, wird der Snapshot betroffener Checklisten wie bisher gelöscht, damit der nächste Lauf sauber neu aufsetzt.

### 3.5 Rückgabewerte (`SortResult`)
- `ChecklistSortSummary.total_items` und `SortResult.total_items` zählen weiterhin die **echten Einkaufsartikel** (ohne `--- …`-Überschriften), damit die Anzeige in der Web-UI konsistent bleibt.
- `learning_applied` / `learned_departments` werden auch gesetzt, wenn sich `market.departments` durch Hinzufügen, Umbenennen, Löschen oder Verschieben von Überschriften geändert hat.

---

## 4. Bewusst dem Umsetzer überlassen
- Konkrete Modulaufteilung (ob Header-Parsing und Struktur-Diff direkt in `app/sorter.py` oder in einem eigenen Hilfsmodul wie `app/headers.py` liegen).
- Exakte Vergabe der Trello-`pos`-Werte bei geänderter Gesamtanzahl der Einträge (solange alle finalen Positionen streng monoton steigend und endlich sind und möglichst wenige `PUT`-Aufrufe entstehen).
- Exakte Benennung interner Hilfsfunktionen und Datenklassen für den Sync-Plan.
