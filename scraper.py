"""
JNTUACEA portal client (plain requests + BeautifulSoup, no browser, no cloudscraper).

Flow: GET login page -> POST login (_csrf, secretcode, username, password, "None")
      -> studenthome.php -> POST studentsubjects.php -> POST studentsubatt.php per subject.
"""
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
