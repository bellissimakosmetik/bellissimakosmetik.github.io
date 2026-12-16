# Google-Bewertung für Bellissima

Diese Automatik aktualisiert ausschließlich den Sterndurchschnitt, die Anzahl
der Google-Bewertungen und das Datum des erfolgreichen Abrufs in der bestehenden
Card der Startseite. Die veröffentlichten Werte stehen direkt im HTML.
Website-Besucher lösen dafür keine Google-Anfrage aus.

## Ablauf

- Täglich um **06:17 Uhr Europe/Berlin** ruft Python die öffentliche
  Google-Maps-Einbettung für Bellissima ab. Sommer- und Winterzeit berücksichtigt der
  Zeitzonenparameter im Workflow.
- Der erste Push mit dem mitgelieferten `published-baseline`-Datensatz startet
  ebenfalls einen frischen Abruf.
- Ein erfolgreicher Abruf wird zunächst vollständig validiert. `index.html`
  und `last-good.json` werden anschließend zusammen auf dem neuesten Stand von
  `main` aktualisiert; es gibt keinen Force-Push.
- Die Automatik verwendet einen bereits gestarteten oder abgeschlossenen
  GitHub-Pages-Build für denselben Commit. Fehlt er nach einer kurzen Wartezeit,
  fordert sie einen Build aus der Repositorywurzel von `main` an. Erst wenn der
  Build abgeschlossen ist und die öffentliche Bewertungskarte mit den
  gespeicherten Werten übereinstimmt, meldet der Workflow Erfolg.
- Ein normaler Hugo-Deploy über den bereits vorhandenen PAT löst den
  Wiederherstellungsmodus aus: Die zuletzt erfolgreich gespeicherten Werte werden
  in das frisch erzeugte HTML eingesetzt, ohne Google erneut abzufragen.

Der Hugo-Workflow kopiert `public/*` in das Veröffentlichungsrepository
und löscht dessen übrige Dateien nicht. Deshalb bleiben die hier unter `.github`
abgelegten Automatikdateien und der gespeicherte Stand bei normalen Deployments
erhalten. Falls diese Veröffentlichung später auf Löschen oder vollständiges
Ersetzen umgestellt wird, muss sie `.github` ausdrücklich erhalten.

## Daten und Ausfallschutz

Der [fehlgeschlagene Lauf](https://github.com/bellissimakosmetik/bellissimakosmetik.github.io/actions/runs/49903134964)
sah im Maps-Kopf nur die Sterne. Auch die Antwort von `/maps/preview/place`
enthielt auf dem [Diagnose-Runner](https://github.com/bellissimakosmetik/bellissimakosmetik.github.io/actions/runs/49905115779)
keine Anzahl im Bewertungsfeld.

Der [Live-Test der Einbettung](https://github.com/bellissimakosmetik/bellissimakosmetik.github.io/actions/runs/49905983430)
bestätigte beide Angaben im selben Unternehmensdatensatz. `scrape.py` liest
das JSON-Argument eines einzigen `initEmbed`-Aufrufs, ohne JavaScript
auszuführen. Im Profil unter `[21][3]` stehen folgende Felder.

| Position im Profil | Erwarteter Inhalt |
| --- | --- |
| `[0][3]` und `[27]` | CID `15154059232500642343` und Place-ID `ChIJQeaBoQXjlkcRJ_JtEpUITtI` |
| `[1]`, `[2]` und `[11][1]` | Bellissima Kosmetik & Head Spa, 76437 Rastatt und bellissima-rastatt.de |
| `[3]` und `[4]` | Numerischer Durchschnitt und vollständige Anzahl mit „review“ oder „reviews“ in der englischen Einbettung |

Google kann dieses Format ändern. Bei fehlenden Feldern zuerst die aktuelle
Antwort auf dem Runner prüfen. Die Automatik übernimmt bei einem Teilbefund
keine Einzelwerte aus dem Cache. Sie folgt keinen Weiterleitungen und wiederholt
nur einen vorübergehenden Verbindungsfehler oder HTTP 502, 503 oder 504 einmal.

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

Die Automatik läuft in `bellissimakosmetik/bellissimakosmetik.github.io`
auf `main`. Für den Abruf reicht die Python-Standardbibliothek.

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

Die Offline-Prüfungen laufen mit Python ab 3.9. GitHub Actions verwendet 3.12.

```bash
python3 -m unittest discover -s .github/google_rating -p 'test_*.py' -v
python3 .github/google_rating/update.py check
```

Ein bewusst gestarteter, ausschließlich lesender Live-Test:

```bash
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
