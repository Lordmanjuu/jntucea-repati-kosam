"""
JNTUACEA Attendance Checker - single file (Termux / Pydroid 3 / any Python)
Developed by Manjunath - CSE AI & ML

Install once:   pip install requests beautifulsoup4
Run:            python attendance_final.py
"""
import sys
import getpass

import os
import time
from concurrent.futures import ThreadPoolExecutor

import requests
from bs4 import BeautifulSoup

BASE_URL = os.environ.get("ATTEND_BASE_URL", "https://jntuaceastudents.classattendance.in/")
if not BASE_URL.endswith("/"):
    BASE_URL += "/"

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "Connection": "keep-alive",
    "Referer": BASE_URL,
    "Upgrade-Insecure-Requests": "1",
}


class PortalError(ValueError):
    """Login failed / portal unreachable / blocked. ValueError so app.py returns 401."""


def looks_blocked(resp):
    head = resp.text[:4000].lower()
    if "just a moment" in head or "cf-browser-verification" in head:
        return True
    return resp.status_code in (403, 429, 503) and "cloudflare" in head


def all_inputs(form):
    return {i["name"]: i.get("value", "") for i in form.find_all("input") if i.get("name")}


def _new_session():
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def login(username, password):
    s = _new_session()
    try:
        r = s.get(BASE_URL, timeout=30)
    except requests.RequestException as e:
        raise PortalError("Could not reach the college portal: %s" % e)
    if looks_blocked(r):
        raise PortalError("Portal is showing a bot check right now. Try again in a minute.")
    soup = BeautifulSoup(r.text, "html.parser")
    pw = soup.find("input", {"name": "password"})
    form = pw.find_parent("form") if pw else None
    payload = all_inputs(form) if form else {}
    payload.update({"username": username, "password": password})
    payload.setdefault("None", "")
    try:
        r = s.post(BASE_URL, data=payload, timeout=30,
                   headers={"Referer": BASE_URL, "Origin": BASE_URL.rstrip("/")})
    except requests.RequestException as e:
        raise PortalError("Login request failed: %s" % e)
    if looks_blocked(r):
        raise PortalError("Portal is showing a bot check right now. Try again in a minute.")
    still_login = BeautifulSoup(r.text, "html.parser").find("input", {"name": "password"})
    if "studenthome.php" not in str(r.url).lower() and still_login:
        raise PortalError("Wrong roll number or password.")
    return s


def get_student_details(session):
    r = session.get(BASE_URL + "studenthome.php", timeout=30)
    soup = BeautifulSoup(r.text, "html.parser")
    info = {}
    for card in soup.find_all("div", class_="card"):
        head = card.find("div", class_="card-header")
        if head and "My Details" in head.text:
            for li in card.find_all("li", class_="list-group-item"):
                strong = li.find("strong")
                if strong:
                    info[strong.text.replace(":", "").strip()] = \
                        li.text.replace(strong.text, "").strip()
            break

    payload = None
    for form in soup.find_all("form"):
        if "studentsubjects" in (form.get("action") or "").lower():
            payload = all_inputs(form)
            break
    if payload is None:
        def hidden(*names):
            for n in names:
                el = soup.find("input", {"name": n})
                if el and el.get("value"):
                    return el["value"]
            return ""
        payload = {"student_id": hidden("roll_no", "student_id", "admission"),
                   "class_id": hidden("class_id"),
                   "classname": hidden("classname"),
                   "acad_year": hidden("acad_year")}
        csrf = hidden("_csrf")
        if csrf:
            payload["_csrf"] = csrf
    info["_payload"] = payload
    return info


def get_subjects(session, info):
    r = session.post(BASE_URL + "studentsubjects.php", data=info["_payload"], timeout=30)
    soup = BeautifulSoup(r.text, "html.parser")
    subjects = []
    for form in soup.find_all("form"):
        d = all_inputs(form)
        if d:
            subjects.append(d)
    return subjects


def fetch_single(session, sub):
    name = sub.get("sub_fullname", "Unknown")
    for _ in range(3):
        try:
            r = session.post(BASE_URL + "studentsubatt.php", data=sub, timeout=30)
            table = BeautifulSoup(r.text, "html.parser").find("table", class_="table")
            if not table:
                raise ValueError("no table")
            records = []
            for row in table.find_all("tr"):
                td = row.find_all("td")
                if len(td) >= 3:
                    records.append({"date": td[0].text.strip(), "status": td[2].text.strip()})
            total = len(records)
            present = sum(1 for x in records if x["status"].lower() == "present")
            return {"subject": name, "total": total, "present": present,
                    "absent": total - present,
                    "percent": round(present * 100 / total, 1) if total else 0.0,
                    "records": records}
        except Exception:
            time.sleep(1.5)
    return {"subject": name, "total": 0, "present": 0, "absent": 0,
            "percent": 0.0, "records": []}


def fetch_all_attendance(session, subjects):
    with ThreadPoolExecutor(max_workers=4) as ex:
        return list(ex.map(lambda s: fetch_single(session, s), subjects))


# ------------------------------------------------------------------ CLI
USE_COLOR = sys.stdout.isatty()
GREEN, YELLOW, RED, CYAN, DIM = "92", "93", "91", "96", "2"


def c(text, code):
    return "\033[%sm%s\033[0m" % (code, text) if USE_COLOR else str(text)


def need_classes(p, t):
    """Classes to attend in a row to reach 75%."""
    return max(3 * t - 4 * p, 0)


def can_skip(p, t):
    """Classes you can still miss and stay at 75%."""
    return max((4 * p) // 3 - t, 0)


def colour_for(pct):
    return GREEN if pct >= 85 else YELLOW if pct >= 75 else RED


def bar(pct, width=20):
    n = int(round(pct / 100 * width))
    return c("#" * n, colour_for(pct)) + c("." * (width - n), DIM)


def show(info, results):
    results = sorted(results, key=lambda x: x["percent"])
    tp = sum(r["present"] for r in results)
    tt = sum(r["total"] for r in results)
    overall = round(tp * 100 / tt, 1) if tt else 0.0
    print("\n" + "=" * 44)
    print(c(info.get("Name", "Student"), CYAN), "|", info.get("Roll No", ""))
    print("=" * 44)
    print("OVERALL: %s  (%d/%d)" % (c("%.1f%%" % overall, colour_for(overall)), tp, tt))
    if overall < 75:
        print(c("Attend %d more classes in a row to reach 75%%." % need_classes(tp, tt), RED))
    else:
        print(c("You can still skip %d classes." % can_skip(tp, tt), GREEN))
    print("-" * 44)
    for i, r in enumerate(results, 1):
        p, t = r["present"], r["total"]
        n = need_classes(p, t)
        note = "need %d" % n if n else "skip %d" % can_skip(p, t)
        print("%2d. %s" % (i, r["subject"][:34]))
        print("    %s %s  %d/%d  (%s)" % (bar(r["percent"]),
              c("%5.1f%%" % r["percent"], colour_for(r["percent"])), p, t, note))
    return results


def drill(results):
    while True:
        ch = input("\nSubject number for date-wise list (q to quit): ").strip().lower()
        if ch in ("q", "quit", ""):
            return
        if ch.isdigit() and 1 <= int(ch) <= len(results):
            r = results[int(ch) - 1]
            print("\n" + c(r["subject"], CYAN))
            for rec in r["records"]:
                ok = rec["status"].lower() == "present"
                print("  %s  %s" % (rec["date"], c(rec["status"], GREEN if ok else RED)))


def main():
    print(c("\n  JNTUACEA Attendance Checker", CYAN))
    print(c("  Developed by Manjunath - CSE AI & ML\n", DIM))
    username = input("Roll number: ").strip()
    try:
        password = getpass.getpass("Password: ")
    except Exception:
        password = input("Password: ")
    try:
        session = login(username, password)
        print(c("Logged in. Fetching attendance...", GREEN))
        info = get_student_details(session)
        subjects = get_subjects(session, info)
        if not subjects:
            print(c("No subjects found - semester may not be active.", YELLOW))
            return
        drill(show(info, fetch_all_attendance(session, subjects)))
    except PortalError as e:
        print(c(str(e), RED))
    except requests.RequestException as e:
        print(c("Network error: %s" % e, RED))


if __name__ == "__main__":
    main()
