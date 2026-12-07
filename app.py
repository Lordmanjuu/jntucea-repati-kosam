"""Flask API and web application for the JNTUACEA attendance checker."""

import math
import os

import requests
from flask import Flask, jsonify, render_template, request

from scraper import (
    PortalError,
    fetch_all_attendance,
    get_student_details,
    get_subjects,
    login,
)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024  # credentials payload should be tiny


def attendance_need(present, total, threshold=75):
    """Consecutive classes required to reach the attendance threshold."""
    if total <= 0 or present / total >= threshold / 100:
        return 0
    return math.ceil((threshold * total - 100 * present) / (100 - threshold))


def attendance_skip(present, total, threshold=75):
    """Classes that can be missed while staying at or above the threshold."""
    if total <= 0:
        return 0
    return max(math.floor((100 * present - threshold * total) / threshold), 0)


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/health")
def health():
    return jsonify({"status": "ok"})


@app.post("/api/attendance")
def attendance():
    payload = request.get_json(silent=True) or {}
    username = str(payload.get("username", "")).strip()
    password = payload.get("password", "")

    if not username or not isinstance(password, str) or not password:
        return jsonify({"error": "Enter both your roll number and password."}), 400
    if len(username) > 64 or len(password) > 256:
        return jsonify({"error": "Invalid credentials format."}), 400

    session = None
    try:
        session = login(username, password)
        student = get_student_details(session)
        subject_forms = get_subjects(session, student)
        if not subject_forms:
            return jsonify({
                "error": "No subjects were found. Your semester may not be active on the portal."
            }), 404

        subjects = fetch_all_attendance(session, subject_forms)
        valid_subjects = [item for item in subjects if item["total"] > 0]
        if not valid_subjects:
            return jsonify({
                "error": "The portal did not return attendance records. Please try again later."
            }), 502

        present = sum(item["present"] for item in valid_subjects)
        total = sum(item["total"] for item in valid_subjects)
        overall = round((present / total) * 100, 1) if total else 0.0

        for item in valid_subjects:
            item["status"] = (
                "safe" if item["percent"] >= 85
                else "warn" if item["percent"] >= 75
                else "danger"
            )
            item["skip"] = attendance_skip(item["present"], item["total"])
            item["need"] = attendance_need(item["present"], item["total"])

        return jsonify({
            "name": student.get("Name") or student.get("Student Name") or "Student",
            "roll": student.get("Roll No") or username,
            "branch": student.get("Branch") or student.get("Course") or "",
            "overall": overall,
            "present": present,
            "total": total,
            "skip": attendance_skip(present, total),
            "need": attendance_need(present, total),
            "subjects": valid_subjects,
        })

    except PortalError as exc:
        return jsonify({"error": str(exc)}), 401
    except requests.RequestException:
        app.logger.warning("Attendance portal request failed.")
        return jsonify({"error": "Could not connect to the attendance portal. Try again later."}), 502
    except Exception:
        app.logger.exception("Unexpected attendance processing error.")
        return jsonify({"error": "Something went wrong while reading attendance. Please try again."}), 500
    finally:
        if session is not None:
            session.close()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
