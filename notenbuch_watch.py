"""
Notenbuch-Watcher fuer das Intranet Sek II (in2.tam.ch, BZU).

Meldet sich mit deinem normalen Lernenden-Login an, liest alle Noten des
aktuellen Semesters ueber die internen Notenbuch-Schnittstellen und schickt
eine E-Mail, sobald eine Note neu dazugekommen ist oder sich geaendert hat.

Konfiguration ueber Umgebungsvariablen (siehe README.md).
"""

import json
import os
import smtplib
import sys
from email.message import EmailMessage
from pathlib import Path

from playwright.sync_api import sync_playwright

SCHOOL = os.environ.get("TAM_SCHOOL", "bzu")
LOGIN_URL = "https://in2.tam.ch/login"
GRADEBOOK_URL = f"https://in2.tam.ch/intranet/{SCHOOL}/default/gradebook/index"
STATE_FILE = Path(os.environ.get("STATE_FILE", "state/grades.json"))

# Laeuft im Kontext von intranet.tam.ch (iframe), daher gehen die Session-Cookies mit.
FETCH_ALL_GRADES_JS = """
async (school) => {
  const post = (url, data) => fetch(url, {
    method: 'POST', credentials: 'include',
    headers: {'Content-Type': 'application/x-www-form-urlencoded',
              'X-Requested-With': 'XMLHttpRequest'},
    body: new URLSearchParams(data)
  }).then(r => r.json());

  const studentId = String(intranet.gradebook.list.studentId);
  const periods = await fetch(`/${school}/gradebook/ajax-get-periods`,
                              {credentials: 'include'}).then(r => r.json());
  const period = periods.data.find(p => p.current) || periods.data[0];
  const courses = await post(`/${school}/gradebook/ajax-get-courses-for-period`,
                             {periodId: period.periodId, view: 'list'});
  const result = {period: period.periodName || String(period.periodId), courses: []};
  for (const c of courses.data) {
    const g = await post(`/${school}/gradebook/ajax-list-get-grades`,
                         {studentId, courseId: c.courseId, periodId: period.periodId});
    result.courses.push({course: c.courseName, grades: (g.data || [])});
  }
  return result;
}
"""


def env(name: str) -> str:
    value = (os.environ.get(name) or "").strip()  # Zeilenumbrueche aus Secrets entfernen
    if not value:
        sys.exit(f"Umgebungsvariable {name} fehlt.")
    return value


DIAG_JS = """
() => ({
  inputs: [...document.querySelectorAll('input')]
    .filter(i => i.offsetParent !== null && i.type !== 'hidden')
    .map(i => `${i.type}:${i.name || i.id}`),
  buttons: [...document.querySelectorAll('button, input[type=submit]')]
    .filter(b => b.offsetParent !== null)
    .map(b => (b.innerText || b.value || '').trim()).filter(Boolean),
  messages: [...document.querySelectorAll('.error, .k-error, .alert, [class*=error], [class*=message]')]
    .filter(e => e.offsetParent !== null)
    .map(e => e.innerText.trim()).filter(Boolean).slice(0, 5)
})
"""


def wait_for_login(page) -> None:
    """Wartet, bis der Login auf in2.tam.ch zurueckleitet. Sonst: Diagnose ins Log."""
    for _ in range(45):
        if page.url.startswith("https://in2.tam.ch/") and "/login" not in page.url:
            page.wait_for_load_state("networkidle")
            return
        # Shibboleth-Seite "Informationsfreigabe" (Accept/Reject): Freigabe an in2.tam.ch bestaetigen
        try:
            proceed = page.locator("[name=_eventId_proceed]:visible")
            if proceed.count():
                proceed.first.click()
        except Exception:
            pass  # Seite wechselt gerade
        page.wait_for_timeout(1000)
    host = page.url.split("?")[0]
    try:
        diag = page.evaluate(DIAG_JS)
    except Exception as e:  # Seite mitten in einer Navigation
        diag = {"fehler": str(e)}
    raise RuntimeError(
        f"Login nicht abgeschlossen. Haengt auf: {host}\n"
        f"Sichtbare Felder: {diag.get('inputs')}\n"
        f"Buttons: {diag.get('buttons')}\n"
        f"Meldungen: {diag.get('messages')}"
    )


def fetch_grades() -> dict:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            # Schritt 1: E-Mail-Adresse auf in2.tam.ch
            page.goto(LOGIN_URL, wait_until="networkidle")
            page.locator("input").first.fill(env("TAM_EMAIL"))
            page.get_by_role("button", name="Anmelden").click()

            # Schritt 2: Benutzername + Passwort auf der Login-Seite
            # (Shibboleth-Login auf aai.tam.ch: Felder j_username / j_password)
            pw = page.locator("input[name=j_password]")
            pw.wait_for(timeout=30_000)
            user = page.locator("input[name=j_username]:visible, input[name=loginuser]:visible")
            if user.count() == 0:
                user = page.locator("input[type=text]:visible")
            user.first.fill(env("TAM_USERNAME"))
            pw.fill(env("TAM_PASSWORD"))
            submit = page.locator("button[type=submit]:visible, input[type=submit]:visible")
            if submit.count():
                submit.first.click()
            else:
                pw.press("Enter")
            wait_for_login(page)

            # Schritt 3: Notenbuch oeffnen (laedt intranet.tam.ch im iframe)
            page.goto(GRADEBOOK_URL, wait_until="networkidle")
            frame = None
            for _ in range(30):
                frame = next((f for f in page.frames
                              if "intranet.tam.ch" in f.url and "gradebook" in f.url), None)
                if frame:
                    break
                page.wait_for_timeout(1000)
            if not frame:
                raise RuntimeError("Notenbuch-iframe nicht gefunden (Login fehlgeschlagen?)")
            frame.wait_for_function(
                "() => window.intranet && intranet.gradebook && intranet.gradebook.list "
                "&& intranet.gradebook.list.studentId", timeout=30_000)
            return frame.evaluate(FETCH_ALL_GRADES_JS, SCHOOL)
        except Exception:
            page.screenshot(path="debug_login.png", full_page=True)
            raise
        finally:
            browser.close()


def flatten(data: dict) -> dict:
    """Macht aus der API-Antwort ein Dict {eindeutiger_schluessel: note}."""
    out = {}
    for c in data["courses"]:
        for g in c["grades"]:
            if g.get("title") == "Schnitt":
                continue
            key = f'{c["course"]}|{g.get("title")}|{g.get("date")}'
            out[key] = {
                "course": c["course"], "title": g.get("title"), "date": g.get("date"),
                "value": g.get("value"), "weight": g.get("gradeWeight"),
                "stroked": g.get("isGradeStroked") == "1",
            }
    return out


def averages(data: dict) -> dict:
    return {c["course"]: next((g["value"] for g in c["grades"]
                               if g.get("title") == "Schnitt"), None)
            for c in data["courses"]}


def send_mail(subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = env("SMTP_USER")
    msg["To"] = (os.environ.get("MAIL_TO") or "").strip() or env("SMTP_USER")
    msg.set_content(body)
    host = (os.environ.get("SMTP_HOST") or "smtp.gmail.com").strip()
    user = env("SMTP_USER")
    password = env("SMTP_PASSWORD").replace(" ", "")  # App-Passwort ohne Leerzeichen
    print(f"SMTP: {host}:587 als {user[:3]}***@{user.split('@')[-1]} "
          f"(Passwortlaenge {len(password)})")
    try:
        with smtplib.SMTP(host, 587, timeout=30) as s:
            s.starttls()
            s.login(user, password)
            s.send_message(msg)
    except (smtplib.SMTPAuthenticationError, smtplib.SMTPServerDisconnected) as e:
        sys.exit(
            f"Mail-Login abgelehnt ({e}).\n"
            "Pruefe: SMTP_USER ist eine Gmail-Adresse, SMTP_PASSWORD ist ein "
            "16-stelliges Google-App-Passwort (nicht dein normales Passwort).")


def main() -> None:
    data = fetch_grades()
    current = flatten(data)
    avgs = averages(data)

    if os.environ.get("TEST_MAIL", "").lower() == "true":
        body = "Test-Mail vom Notenbuch-Watcher. Der Mailversand funktioniert.\n\n"
        body += f"Semester {data['period']}, aktuelle Schnitte:\n"
        body += "".join(f"  {c}: {a or '-'}\n" for c, a in avgs.items())
        send_mail("Test: Notenbuch-Watcher", body)
        print("Test-Mail gesendet.")

    if not STATE_FILE.exists():
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(current, ensure_ascii=False, indent=1))
        print(f"Erster Lauf: {len(current)} Noten als Ausgangsstand gespeichert.")
        return

    previous = json.loads(STATE_FILE.read_text())
    changes = []
    for key, g in current.items():
        old = previous.get(key)
        if old is None:
            changes.append(("Neu", g))
        elif old["value"] != g["value"] or old["stroked"] != g["stroked"]:
            changes.append((f'Geaendert (vorher {old["value"]})', g))

    if changes:
        lines = []
        for label, g in changes:
            lines.append(
                f'{label}: {g["course"]}\n'
                f'  {g["title"]}: {g["value"]} (Gewichtung {g["weight"]}, {g["date"]})\n'
                f'  Neuer Schnitt: {avgs.get(g["course"])}\n')
        subject = ("Neue Note: " + changes[0][1]["course"]) if len(changes) == 1 \
            else f"{len(changes)} neue/geaenderte Noten im Notenbuch"
        send_mail(subject, "\n".join(lines) + f"\n{GRADEBOOK_URL}\n")
        print(f"{len(changes)} Aenderung(en) gemeldet.")
    else:
        print("Keine neuen Noten.")

    STATE_FILE.write_text(json.dumps(current, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
