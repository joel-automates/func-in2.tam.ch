"""
Notenbuch-Watcher fuer das Intranet Sek II (in2.tam.ch, BZU).

Meldet sich mit deinem normalen Lernenden-Login an, liest alle Noten des
aktuellen Semesters ueber die internen Notenbuch-Schnittstellen und schickt
eine E-Mail, sobald eine Note neu dazugekommen ist oder sich geaendert hat.

Konfiguration ueber Umgebungsvariablen (siehe README.md).
"""

import html
import json
import os
import re
import smtplib
import sys
from datetime import datetime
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


def recipients() -> list:
    """MAIL_TO darf mehrere Adressen enthalten, getrennt mit Komma oder Semikolon."""
    raw = (os.environ.get("MAIL_TO") or "").replace(";", ",")
    found = [a.strip() for a in raw.split(",") if a.strip()]
    return found or [env("SMTP_USER")]


def send_mail(subject: str, text: str, html: str | None = None) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"Notenbuch <{env('SMTP_USER')}>"
    msg["To"] = ", ".join(recipients())
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    host = (os.environ.get("SMTP_HOST") or "smtp.gmail.com").strip()
    user = env("SMTP_USER")
    password = env("SMTP_PASSWORD").replace(" ", "")  # App-Passwort ohne Leerzeichen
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
    print(f"Mail an {len(recipients())} Empfaenger gesendet.")


# ---------- Formatierung ----------

def course_name(name: str) -> str:
    """'Englisch (dritte Sprache) (T4T25b)' -> 'Englisch (dritte Sprache)'"""
    return re.sub(r"\s*\([A-Za-z0-9]+\)\s*$", "", name).lstrip("- ").strip()


def fmt_date(value) -> str:
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        return str(value or "")


def fmt_grade(value) -> str:
    try:
        return f"{float(value):.2f}".rstrip("0").rstrip(".") if "." in str(value) else str(value)
    except (TypeError, ValueError):
        return str(value or "-")


def grade_color(value) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "#6b7280"
    if v >= 5:
        return "#15803d"   # gruen
    if v >= 4:
        return "#b45309"   # orange
    return "#b91c1c"       # rot


def _num(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def short_course(name: str) -> str:
    """'Naturwissenschaften (Chemie) (T4T25b)' -> 'Chemie', 'Englisch (dritte Sprache)' -> 'Englisch'"""
    name = course_name(name)
    m = re.match(r"Naturwissenschaften \((.+)\)", name)
    if m:
        return m.group(1)
    return name.split(" (")[0].replace(" Schwerpunktfach", "")


def build_mail(changes: list, avgs: dict, period: str) -> tuple:
    """Mail OHNE Notenwerte und Schnitte: nur welches Fach / welche Pruefung neu ist."""
    count = len(changes)
    if count == 1:
        label, g = changes[0]
        course = short_course(g["course"])
        subject = (f"📬 Neue Note in {course} ist online!" if label == "Neu"
                   else f"✏️ Note in {course} wurde angepasst")
    else:
        subject = f"📬 {count} neue Noten sind online!"

    text_lines, cards = [], []
    for label, g in changes:
        course = course_name(g["course"])
        badge = "NEU" if label == "Neu" else "ANGEPASST"
        text_lines.append(f"{badge}: {course}\n  {g['title']} ({fmt_date(g['date'])})\n")
        cards.append(f"""
        <tr><td style="padding:0 0 12px 0;">
          <table width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #e5e7eb;border-radius:10px;">
            <tr><td style="padding:14px 16px;">
              <div style="font-size:11px;font-weight:bold;letter-spacing:.5px;color:#2563eb;">{badge}</div>
              <div style="font-size:16px;font-weight:bold;color:#111827;margin-top:2px;">{html.escape(course)}</div>
              <div style="font-size:14px;color:#374151;margin-top:4px;">{html.escape(str(g['title']))}</div>
              <div style="font-size:12px;color:#6b7280;margin-top:6px;">{fmt_date(g['date'])}</div>
            </td></tr>
          </table>
        </td></tr>""")

    text = "\n".join(text_lines) + f"\nNotenbuch: {GRADEBOOK_URL}\n"
    title = "Eine neue Note ist online" if count == 1 else f"{count} neue Noten sind online"
    body_html = f"""<!DOCTYPE html>
<html><body style="margin:0;padding:0;background:#f3f4f6;font-family:Segoe UI,Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f3f4f6;padding:24px 0;">
    <tr><td align="center">
      <table width="480" cellpadding="0" cellspacing="0" style="max-width:480px;background:#ffffff;border-radius:12px;">
        <tr><td style="padding:20px 20px 8px 20px;">
          <div style="font-size:12px;color:#6b7280;">Notenbuch · {html.escape(period)}</div>
          <div style="font-size:20px;font-weight:bold;color:#111827;margin-top:4px;">{title}</div>
        </td></tr>
        <tr><td style="padding:12px 20px 4px 20px;">
          <table width="100%" cellpadding="0" cellspacing="0">{''.join(cards)}
          </table>
        </td></tr>
        <tr><td align="center" style="padding:4px 20px 22px 20px;">
          <a href="{GRADEBOOK_URL}" style="display:inline-block;background:#2563eb;color:#ffffff;text-decoration:none;font-size:14px;padding:10px 18px;border-radius:8px;">Notenbuch öffnen</a>
        </td></tr>
      </table>
    </td></tr>
  </table>
</body></html>"""
    return subject, text, body_html


def main() -> None:
    data = fetch_grades()
    current = flatten(data)
    avgs = averages(data)

    if os.environ.get("TEST_MAIL", "").lower() == "true":
        # Beispiel-Mail mit der zuletzt eingetragenen Note
        latest = max(current.values(), key=lambda g: str(g["date"]), default=None)
        if latest:
            subject, text, body_html = build_mail([("Neu", latest)], avgs, data["period"])
            send_mail("[Test] " + subject, text, body_html)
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
            changes.append((old["value"], g))   # Label = alte Note

    if changes:
        subject, text, body_html = build_mail(changes, avgs, data["period"])
        send_mail(subject, text, body_html)
        print(f"{len(changes)} Aenderung(en) gemeldet.")
    else:
        print("Keine neuen Noten.")

    STATE_FILE.write_text(json.dumps(current, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
