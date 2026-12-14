# Google-Bewertung für Bellissima

Diese Automatik aktualisiert ausschließlich den Sterndurchschnitt, die Anzahl
der Google-Bewertungen und das Datum des erfolgreichen Abrufs in der bestehenden
Card der Startseite. Die veröffentlichten Werte stehen direkt im HTML.
Website-Besucher lösen dafür keine Google-Anfrage aus.

## Ablauf

- Täglich um **06:17 Uhr Europe/Berlin** liest Playwright das öffentliche
  Google-Maps-Unternehmensprofil aus. Sommer- und Winterzeit berücksichtigt der
  Zeitzonenparameter im Workflow.
- Der erste Push mit dem mitgelieferten `published-baseline`-Datensatz startet
  ebenfalls einen frischen Abruf.
- Ein erfolgreicher Abruf wird zunächst vollständig validiert. `index.html`
  und `last-good.json` werden anschließend zusammen auf dem neuesten Stand von
  `main` aktualisiert; es gibt keinen Force-Push.
- Der bestehende GitHub-Pages-Build aus `main` / Repositorywurzel wird ausdrücklich
  angefordert. Das ist nötig, weil Änderungen mit `GITHUB_TOKEN` nicht automatisch
  einen weiteren Push-Workflow oder Pages-Build starten. Danach prüft der Workflow
  die Card auf der öffentlichen Website.
- Ein normaler Hugo-Deploy über den bereits vorhandenen PAT löst den
  Wiederherstellungsmodus aus: Die zuletzt erfolgreich gespeicherten Werte werden
  in das frisch erzeugte HTML eingesetzt, ohne Google erneut abzufragen.

Der gelieferte Hugo-Workflow kopiert `public/*` in das Veröffentlichungsrepository
und löscht dessen übrige Dateien nicht. Deshalb bleiben die hier unter `.github`
abgelegten Automatikdateien und der gespeicherte Stand bei normalen Deployments
erhalten. Falls diese Veröffentlichung später auf Löschen oder vollständiges
Ersetzen umgestellt wird, muss sie `.github` ausdrücklich erhalten.

## Daten und Ausfallschutz

Erwartetes Profil: `ChIJQeaBoQXjlkcRJ_JtEpUITtI`,
**Bellissima Kosmetik & Head Spa** in Rastatt. Der Scraper prüft außerdem den
Unternehmensnamen sowie Adresse beziehungsweise Website.

Gespeichert werden nur öffentliche Gesamtwerte, Profilkennung und Abrufmetadaten.
Es werden keine einzelnen Rezensionen, Namen von Rezensenten, Kontozugangsdaten
oder Google-API-Schlüssel gespeichert. Das Repository und diese Gesamtwerte sind
öffentlich sichtbar.

Bei blockiertem Zugriff, CAPTCHA, Zeitüberschreitung, unklaren Zahlen, falschem
Profil oder geänderter HTML-Struktur bricht der Ablauf ab. Ein fehlgeschlagener
Abruf verändert weder die bisherigen Werte noch deren sichtbares Datum.
Sinkende Bewertungen oder Bewertungszahlen sind zulässig; entfernte Rezensionen
werden nicht künstlich wieder hinzugerechnet. Ein erfolgreicher Abruf erneuert
das Datum höchstens einmal pro Berliner Kalendertag, sofern sich die Zahlen
nicht ändern. Es gibt keine leeren Commits zum künstlichen Wachhalten.

## Einrichtung und Rechte

Die Dateien gehören nach `main` in
`bellissimakosmetik/bellissimakosmetik.github.io`, nicht in ein beliebiges
Hugo-Quellrepository. Der separat gelieferte Installer verwendet dafür den
vorhandenen SSH-Zugang, einen frischen temporären Klon und einen normalen Push.
Er verändert das bestehende lokale Hugo-Projekt nicht.

Der Workflow verwendet nur den automatisch von GitHub bereitgestellten
`GITHUB_TOKEN`. Im Prüfjob reichen Leserechte; der Veröffentlichungsjob benötigt
`contents: write` und `pages: write`. Es ist kein zusätzlicher PAT oder
Google-Account einzurichten. Der vorhandene PAT des Hugo-Deployments bleibt
dessen bestehender Zugang.

Actions müssen für das Repository erlaubt sein; Repository- oder
Organisationsregeln dürfen die angeforderten Schreibrechte nicht blockieren.
Ist das eingeschränkt, meldet der Workflow den Fehler. Die Pages-Quelle muss
weiterhin `main` / `/` sein; die Automatik ändert diese Einstellung nicht.

Ein erfolgreicher täglicher Lauf erzeugt durch das neue sichtbare Prüfdatum eine
echte Inhaltsänderung. Bei einem öffentlichen Repository ohne Aktivität können
GitHub-Zeitpläne nach 60 Tagen deaktiviert werden, etwa nach länger andauernden
Abruffehlern. In diesem Fall den Fehler beheben und den Workflow wieder aktivieren.

## Lokal prüfen

Python **ab 3.9**, vorzugsweise 3.12. Für diese Offline-Prüfungen ist keine
Playwright-Installation erforderlich:

```bash
python3 -m unittest discover -s .github/google_rating -p 'test_*.py' -v
python3 .github/google_rating/update.py check
```

Ein bewusst gestarteter, ausschließlich lesender Live-Test:

```bash
python3 -m pip install -r .github/google_rating/requirements.txt
python3 -m playwright install chromium
python3 .github/google_rating/update.py check --live
```

`check` verändert keine Dateien und veröffentlicht nichts. Der Modus `publish`
ist auf GitHub Actions in diesem Repository auf `main` begrenzt.

## Status, manueller Start und Abschalten

Unter [GitHub Actions](https://github.com/bellissimakosmetik/bellissimakosmetik.github.io/actions)
den Workflow **Google-Bewertung aktualisieren** öffnen. Über **Run workflow**
stehen `refresh` für einen frischen Abruf und `restore` für den gespeicherten
Stand zur Verfügung. Zum Abschalten im Workflow-Menü **Disable workflow** wählen.
Die Website bleibt mit ihrem zuletzt veröffentlichten HTML erreichbar.

Vorbereitungsstand des gelieferten Pakets: **54 Offline-Tests bestanden**.
Die verwendeten Google-DOM-Selektoren und der Datensatz **5,0 / 79** wurden am
14.12.2026 lesend am öffentlichen Profil geprüft; die HTML-Verarbeitung wurde
am tatsächlichen Seitenstand geprüft. Ein vollständiger Python/Chromium-Lauf
und die Veröffentlichung durch den neuen GitHub-Workflow sind vor der
Installation noch nicht durch einen CI-Lauf bestätigt. Erst der erfolgreiche
Workflow-Lauf einschließlich Website-Prüfung bestätigt den aktiven Betrieb.
