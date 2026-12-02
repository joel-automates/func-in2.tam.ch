# 📬 Notenbuch-Watcher (Intranet Sek II)

Benachrichtigt per E-Mail, sobald im Notenbuch des Intranets Sek II (`in2.tam.ch`) eine neue Note erscheint oder sich eine bestehende Note ändert.

---

## 1. Einleitung

Der Notenbuch-Watcher ist ein kleines Python-Skript, das automatisch alle 5 Minuten das Notenbuch abfragt. Die Abfrage läuft mit dem normalen Lernenden-Login, spezielle Rechte braucht es nicht. Bei einer Änderung wird eine gestaltete E-Mail an eine oder mehrere Adressen verschickt.

Die E-Mail meldet nur, **dass** eine Note online ist (Fach, Prüfung, Datum), **nicht** den Notenwert. So kann sie auch an Personen gehen, die die Note nicht sehen sollen.

> 📸 *Platzhalter: Screenshot einer Benachrichtigungs-Mail*

## 2. Ausgangslage und Ziel

**Ausgangslage:** Das Intranet Sek II verschickt keine Benachrichtigung, wenn eine Lehrperson eine Note einträgt. Man muss das Notenbuch selbst regelmässig öffnen.

**Ziel:**
- Neue und geänderte Noten automatisch erkennen
- Innerhalb weniger Minuten per E-Mail benachrichtigen
- Keine eigene Infrastruktur betreiben (kein Server, kein laufender PC)
- Zugangsdaten und Notenwerte nicht öffentlich ablegen

## 3. Architektur und Funktionsweise

```
cron-job.org (alle 5 Min.)
      │  POST /actions/workflows/notenbuch.yml/dispatches
      ▼
GitHub Actions (Workflow "Notenbuch pruefen")
      │
      ├─► Playwright (Headless Chromium)
      │      1. in2.tam.ch/login        → E-Mail-Adresse
      │      2. aai.tam.ch (Shibboleth) → Benutzername + Passwort
      │      3. aai.tam.ch              → Datenfreigabe "Accept"
      │      4. in2.tam.ch              → Notenbuch (iframe intranet.tam.ch)
      │
      ├─► Interne Notenbuch-Schnittstellen (JSON)
      │      ajax-get-periods → ajax-get-courses-for-period → ajax-list-get-grades
      │
      ├─► Vergleich mit letztem Stand (Actions-Cache: state/grades.json)
      │
      └─► Bei Änderung: E-Mail über Gmail SMTP
```

**Ablauf pro Lauf**
1. cron-job.org startet den Workflow über die GitHub-API.
2. Der Workflow lädt den letzten bekannten Notenstand aus dem Actions-Cache.
3. Das Skript meldet sich an und liest alle Noten des **aktuellen Semesters** aus.
4. Neue oder geänderte Einträge werden erkannt. Als Schlüssel dient die Kombination Fach + Prüfung + Datum.
5. Bei Änderungen geht eine E-Mail raus. Danach wird der neue Stand im Cache gespeichert.

Beim **allerersten Lauf** wird nur der Ausgangsstand gespeichert und keine Mail verschickt.

## 4. Technische Umsetzung

| Komponente | Zweck |
|---|---|
| `notenbuch_watch.py` | Login, Notenabruf, Vergleich, Mailversand |
| `.github/workflows/notenbuch.yml` | GitHub-Actions-Workflow (Python 3.12, Playwright, Cache) |
| `requirements.txt` | Python-Abhängigkeit (`playwright`) |
| `.gitignore` | Schliesst `state/`, `.env` und Debug-Dateien vom Repo aus |

**Verwendete Technologien:** Python 3.12, Playwright (Chromium headless), GitHub Actions, Actions-Cache, Gmail SMTP (STARTTLS, Port 587), cron-job.org.

**Datenhaltung**
- Notenstand: nur im **Actions-Cache** (`state/grades.json`), **nie** im Repo
- Zugangsdaten: nur in **GitHub Secrets**
- Logs: enthalten weder Noten noch Passwörter, nur «Keine neuen Noten» bzw. die Anzahl Änderungen

## 5. Konfiguration

### 5.1 Voraussetzungen
- GitHub-Konto (Zwei-Faktor-Authentifizierung aktiviert)
- Login für das Intranet Sek II
- Gmail-Konto mit aktivierter Bestätigung in zwei Schritten (für das App-Passwort)
- Konto bei [cron-job.org](https://cron-job.org)

### 5.2 GitHub Secrets
**Settings → Secrets and variables → Actions → New repository secret**

| Secret | Pflicht | Beispiel / Beschreibung |
|---|---|---|
| `TAM_EMAIL` | ✅ | `vorname.nachname@stud.bzu.ch` |
| `TAM_USERNAME` | ✅ | `vorname.nachname` |
| `TAM_PASSWORD` | ✅ | Intranet-Passwort |
| `SMTP_USER` | ✅ | Gmail-Adresse des Absenders |
| `SMTP_PASSWORD` | ✅ | 16-stelliges Google-**App-Passwort** |
| `MAIL_TO` | – | Empfänger, mehrere mit Komma: `a@gmail.com, b@icloud.com`. Ohne Angabe geht die Mail an `SMTP_USER`. |

Optionale Umgebungsvariablen: `TAM_SCHOOL` (Standard `bzu`), `SMTP_HOST` (Standard `smtp.gmail.com`), `STATE_FILE`.

### 5.3 Zeitsteuerung mit cron-job.org
Der eingebaute `schedule` von GitHub ist bei 5-Minuten-Intervallen unzuverlässig. Deshalb startet cron-job.org den Workflow.

**GitHub-Token** (Settings → Developer settings → Fine-grained tokens):
- Repository access: nur dieses Repo
- Permission: **Actions → Read and write**

**Cronjob:**

| Feld | Wert |
|---|---|
| URL | `https://api.github.com/repos/<BENUTZER>/<REPO>/actions/workflows/notenbuch.yml/dispatches` |
| Intervall | alle 5 Minuten |
| Methode | `POST` |
| Header | `Accept: application/vnd.github+json`<br>`Authorization: Bearer <TOKEN>`<br>`X-GitHub-Api-Version: 2022-11-28`<br>`Content-Type: application/json` |
| Body | `{"ref":"main"}` |

Erwartete Antwort: **HTTP 204**.

> 📸 *Platzhalter: Screenshot der Cronjob-Einstellungen*

### 5.4 Erster Lauf und Test-Mail
1. **Actions → Notenbuch pruefen → Run workflow** (ohne Häkchen). Das speichert den Ausgangsstand.
2. **Run workflow** mit Häkchen **«Test-Mail senden»**. Das verschickt eine Beispiel-Mail mit dem Betreff `[Test] …`.

### 5.5 Lokal ausführen (optional)
```bash
pip install -r requirements.txt
python -m playwright install --with-deps chromium

export TAM_EMAIL="vorname.nachname@stud.bzu.ch"
export TAM_USERNAME="vorname.nachname"
export TAM_PASSWORD="..."
export SMTP_USER="absender@gmail.com"
export SMTP_PASSWORD="app-passwort"

python notenbuch_watch.py
```

## 6. Betrieb und Fehlerbehebung

### 6.1 Normaler Betrieb
| Log-Ausgabe | Bedeutung |
|---|---|
| `Erster Lauf: N Noten als Ausgangsstand gespeichert.` | Initialisierung, keine Mail |
| `Keine neuen Noten.` | Alles in Ordnung |
| `N Aenderung(en) gemeldet.` | Mail verschickt |
| `Test-Mail gesendet.` | Manueller Test erfolgreich |

### 6.2 Fehlerbilder
| Fehler | Ursache | Lösung |
|---|---|---|
| `Umgebungsvariable … fehlt` | Secret nicht gesetzt oder falsch benannt | Secret prüfen |
| `Login nicht abgeschlossen. Haengt auf: …` | Passwort falsch/geändert oder Login-Seite umgebaut | `TAM_PASSWORD` aktualisieren. Die Diagnose im Log zeigt sichtbare Felder und Buttons. |
| Diagnose zeigt `mtan` oder `captcha` | Schule hat Zwei-Faktor oder Captcha eingeführt | Von GitHub Actions aus nicht lösbar |
| `Notenbuch-iframe nicht gefunden` | Login unvollständig oder Seitenaufbau geändert | Skript anpassen |
| `Mail-Login abgelehnt` | Kein Gmail-Konto oder kein App-Passwort | Neues App-Passwort erstellen |
| cron-job.org meldet **401** | GitHub-Token abgelaufen oder falsch | Neues Token erstellen und eintragen |
| cron-job.org meldet **403 / 404 / 422** | Fehlende Berechtigung, falsche URL oder fehlender Body | Token-Rechte, URL und Body prüfen |

### 6.3 Wartung
- 🔑 **Ablaufdatum des GitHub-Tokens** im Kalender eintragen und rechtzeitig erneuern.
- 🔒 Nach einer **Änderung des Intranet-Passworts** sofort `TAM_PASSWORD` anpassen, sonst droht eine Kontosperre wegen Fehlversuchen.
- 📧 Nach einer **Änderung des Google-Passworts** ein neues App-Passwort erstellen.
- 🗄️ Wird der Actions-Cache länger als **7 Tage** nicht genutzt, löscht GitHub ihn. Der nächste Lauf gilt dann als «Erster Lauf». Noten aus der Zwischenzeit werden nicht gemeldet.
- 🔔 Bei cron-job.org die Benachrichtigung für fehlgeschlagene Ausführungen aktivieren.

### 6.4 Sicherheit
- Zugangsdaten liegen ausschliesslich in GitHub Secrets und erscheinen nie im Log.
- Notenwerte stehen weder im Repo noch im Log noch in der Mail.
- **Settings → Actions → General:** Fork-Pull-Requests nur mit Freigabe ausführen («Require approval for all external contributors»).
- Das Skript bestätigt auf `aai.tam.ch` automatisch die Freigabe der Benutzerdaten an `in2.tam.ch` («Accept»), wie beim manuellen Login.

---

*Privates Projekt, nicht offiziell von der Schule oder von gyselroth. Nutzung auf eigene Verantwortung und gemäss dem IT-Reglement der Schule.*
