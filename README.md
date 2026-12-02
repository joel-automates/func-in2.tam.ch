# Notenbuch-Watcher (Intranet Sek II / BZU)

Prüft alle 5 Minuten dein Notenbuch auf in2.tam.ch und schickt dir eine E-Mail,
sobald eine Note neu dazukommt oder sich ändert. In der Mail stehen Fach, Prüfung,
Note, Gewichtung und der neue Schnitt.

## So funktioniert es

1. Ein Browser ohne Fenster (Playwright) meldet sich mit deinem Login an:
   zuerst die E-Mail, dann Benutzername und Passwort.
2. Das Skript ruft die internen Schnittstellen des Notenbuchs ab
   (`ajax-get-periods`, `ajax-get-courses-for-period`, `ajax-list-get-grades`),
   und zwar nur für das aktuelle Semester.
3. Es vergleicht die Noten mit dem letzten Stand in `state/grades.json`.
   Beim allerersten Lauf speichert es nur den Ausgangsstand und schickt keine Mail.

## Variante A: GitHub Actions

1. Erstelle ein neues GitHub-Repository und lade diese Dateien hoch.
2. Gehe zu **Settings → Secrets and variables → Actions** und lege diese Secrets an:

   | Secret | Wert |
   |---|---|
   | `TAM_EMAIL` | `joel.schellenberg1@stud.bzu.ch` |
   | `TAM_USERNAME` | `joel.schellenberg1` |
   | `TAM_PASSWORD` | dein Intranet-Passwort |
   | `SMTP_USER` | deine Gmail-Adresse (Absender) |
   | `SMTP_PASSWORD` | ein Gmail-**App-Passwort** (Google-Konto → Sicherheit → App-Passwörter, 2FA muss aktiv sein) |
   | `MAIL_TO` | Empfänger. Ohne diesen Eintrag geht die Mail an `SMTP_USER` |

3. Unter **Actions → Notenbuch pruefen → Run workflow** startest du den ersten Lauf
   von Hand. Er speichert den Ausgangsstand.

**Wichtig zu den Gratis-Minuten:** Ein Lauf dauert etwa 1 bis 1,5 Minuten. Alle 5 Minuten
ergibt das über 10'000 Minuten im Monat. Bei einem **privaten** Repo sind nur 2'000 Minuten
gratis, bei einem **öffentlichen** Repo sind Actions-Minuten unbegrenzt.
Ein öffentliches Repo ist hier unbedenklich: Passwörter liegen in Secrets und sind nicht
sichtbar, die Noten liegen nur im Actions-Cache und nicht im Code, und das Log zeigt nur
«Keine neuen Noten» oder «1 Änderung(en) gemeldet».
Bei einem privaten Repo stellst du den Cron besser auf `*/30 * * * *`.

Weitere Einschränkungen: GitHub startet geplante Läufe oft einige Minuten verspätet.
Ausserdem deaktiviert GitHub Zeitpläne, wenn 60 Tage lang nichts ins Repo committet wurde.
Ein kleiner Commit alle paar Wochen verhindert das.

## Variante B: Raspberry Pi, Heimserver oder eigener PC (echte 5 Minuten)

```bash
pip install -r requirements.txt
python -m playwright install --with-deps chromium

# Zugangsdaten in eine .env-Datei schreiben (nicht ins Git!)
cat > .env <<'EOF'
export TAM_EMAIL="joel.schellenberg1@stud.bzu.ch"
export TAM_USERNAME="joel.schellenberg1"
export TAM_PASSWORD="..."
export SMTP_USER="...@gmail.com"
export SMTP_PASSWORD="app-passwort"
EOF
chmod 600 .env

# Erster Lauf von Hand: speichert den Ausgangsstand
source .env && python notenbuch_watch.py

# Danach per Cron alle 5 Minuten (crontab -e)
*/5 * * * * cd /pfad/zu/notenbuch-watch && . ./.env && python3 notenbuch_watch.py >> watch.log 2>&1
```

## Wenn der Login fehlschlägt

Das Skript speichert dann einen Screenshot `debug_login.png`, auf dem du siehst,
wo es hängen geblieben ist. Am häufigsten liegt es an einem geänderten Passwort
oder an einem neuen Feld auf der Login-Seite.
