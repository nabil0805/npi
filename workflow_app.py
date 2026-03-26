from __future__ import annotations

import hmac
import os
import smtplib
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

from flask import Flask, jsonify, render_template, request


BASE_DIR = Path(__file__).resolve().parent
DATABASE_FILE = Path(os.getenv("WORKFLOW_DB_PATH", str(BASE_DIR / "workflow.db"))).resolve()

SECTION_DEFINITIONS = [
    {
        "number": 1,
        "title": "Pre-Production",
        "tasks": [
            "Order stencil",
            "Complete program script",
            "Receive working data",
        ],
    },
    {
        "number": 2,
        "title": "Production Setup",
        "tasks": [
            "Create Speedprint program",
            "Run boards",
            "Create AOI program",
        ],
    },
    {
        "number": 3,
        "title": "Finalization",
        "tasks": [
            "Create selective solder program",
            "Complete inspection",
        ],
    },
]

app = Flask(__name__)
app.config["JSON_SORT_KEYS"] = False


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DATABASE_FILE)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with closing(get_db()) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_number TEXT NOT NULL UNIQUE,
                product_name TEXT NOT NULL,
                customer_name TEXT,
                created_at TEXT NOT NULL,
                completed_at TEXT
            );

            CREATE TABLE IF NOT EXISTS sections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL,
                section_number INTEGER NOT NULL,
                title TEXT NOT NULL,
                approved_by TEXT,
                approved_at TEXT,
                notified_at TEXT,
                notification_status TEXT,
                FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE,
                UNIQUE(job_id, section_number)
            );

            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                section_id INTEGER NOT NULL,
                task_order INTEGER NOT NULL,
                name TEXT NOT NULL,
                is_done INTEGER NOT NULL DEFAULT 0,
                done_by TEXT,
                done_at TEXT,
                FOREIGN KEY(section_id) REFERENCES sections(id) ON DELETE CASCADE,
                UNIQUE(section_id, task_order)
            );

            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE
            );
            """
        )
        conn.commit()


def qa_password() -> str:
    return os.getenv("QA_APPROVAL_PASSWORD", "Ivan@2026")


def job_creation_password() -> str:
    return os.getenv("JOB_CREATION_PASSWORD", "Cmass@2026")


def email_settings() -> dict[str, str | int | bool] | None:
    host = os.getenv("SMTP_HOST", "").strip()
    port = os.getenv("SMTP_PORT", "587").strip()
    sender = os.getenv("EMAIL_FROM", "").strip()
    recipient = os.getenv("QA_NOTIFICATION_EMAIL", "npathan@cmass-ni.com").strip()
    if not all([host, port, sender, recipient]):
        return None

    return {
        "host": host,
        "port": int(port),
        "username": os.getenv("SMTP_USERNAME", "").strip(),
        "password": os.getenv("SMTP_PASSWORD", "").strip(),
        "sender": sender,
        "recipient": recipient,
        "use_tls": os.getenv("SMTP_USE_TLS", "true").lower() != "false",
        "app_url": os.getenv("APP_BASE_URL", "http://localhost:5001").strip().rstrip("/"),
    }


def add_event(conn: sqlite3.Connection, job_id: int, event_type: str, message: str) -> None:
    conn.execute(
        "INSERT INTO events (job_id, event_type, message, created_at) VALUES (?, ?, ?, ?)",
        (job_id, event_type, message, utc_now_iso()),
    )


def create_job(job_number: str, product_name: str, customer_name: str) -> int:
    now = utc_now_iso()
    with closing(get_db()) as conn:
        cursor = conn.execute(
            "INSERT INTO jobs (job_number, product_name, customer_name, created_at) VALUES (?, ?, ?, ?)",
            (job_number, product_name, customer_name, now),
        )
        job_id = cursor.lastrowid

        for section_definition in SECTION_DEFINITIONS:
            section_cursor = conn.execute(
                "INSERT INTO sections (job_id, section_number, title) VALUES (?, ?, ?)",
                (job_id, section_definition["number"], section_definition["title"]),
            )
            section_id = section_cursor.lastrowid
            for task_order, task_name in enumerate(section_definition["tasks"], start=1):
                conn.execute(
                    "INSERT INTO tasks (section_id, task_order, name) VALUES (?, ?, ?)",
                    (section_id, task_order, task_name),
                )

        add_event(conn, job_id, "job_created", f"Job {job_number} created.")
        conn.commit()
        return job_id


def fetch_job_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            j.id AS job_id,
            j.job_number,
            j.product_name,
            j.customer_name,
            j.created_at,
            j.completed_at,
            s.id AS section_id,
            s.section_number,
            s.title AS section_title,
            s.approved_by,
            s.approved_at,
            s.notified_at,
            s.notification_status,
            t.id AS task_id,
            t.task_order,
            t.name AS task_name,
            t.is_done,
            t.done_by,
            t.done_at
        FROM jobs j
        JOIN sections s ON s.job_id = j.id
        JOIN tasks t ON t.section_id = s.id
        ORDER BY j.created_at DESC, s.section_number ASC, t.task_order ASC
        """
    ).fetchall()


def fetch_events(conn: sqlite3.Connection) -> dict[int, list[dict]]:
    event_rows = conn.execute(
        "SELECT job_id, event_type, message, created_at FROM events ORDER BY created_at DESC"
    ).fetchall()
    events_by_job: dict[int, list[dict]] = {}
    for row in event_rows:
        events_by_job.setdefault(row["job_id"], []).append(
            {
                "type": row["event_type"],
                "message": row["message"],
                "created_at": row["created_at"],
            }
        )
    return events_by_job


def structure_jobs(conn: sqlite3.Connection) -> list[dict]:
    rows = fetch_job_rows(conn)
    events_by_job = fetch_events(conn)
    jobs: dict[int, dict] = {}

    for row in rows:
        job = jobs.setdefault(
            row["job_id"],
            {
                "id": row["job_id"],
                "job_number": row["job_number"],
                "product_name": row["product_name"],
                "customer_name": row["customer_name"],
                "created_at": row["created_at"],
                "completed_at": row["completed_at"],
                "sections": [],
                "events": events_by_job.get(row["job_id"], [])[:12],
            },
        )

        if not job["sections"] or job["sections"][-1]["id"] != row["section_id"]:
            job["sections"].append(
                {
                    "id": row["section_id"],
                    "section_number": row["section_number"],
                    "title": row["section_title"],
                    "approved_by": row["approved_by"],
                    "approved_at": row["approved_at"],
                    "notified_at": row["notified_at"],
                    "notification_status": row["notification_status"],
                    "tasks": [],
                }
            )

        job["sections"][-1]["tasks"].append(
            {
                "id": row["task_id"],
                "task_order": row["task_order"],
                "name": row["task_name"],
                "is_done": bool(row["is_done"]),
                "done_by": row["done_by"],
                "done_at": row["done_at"],
            }
        )

    return [apply_section_state(job) for job in jobs.values()]


def apply_section_state(job: dict) -> dict:
    previous_sections_approved = True
    ready_count = 0
    done_count = 0

    for section in job["sections"]:
        unlocked = previous_sections_approved
        tasks_done = all(task["is_done"] for task in section["tasks"])
        approved = bool(section["approved_at"])

        section["is_unlocked"] = unlocked
        section["is_complete"] = tasks_done
        section["is_approved"] = approved
        section["can_approve"] = unlocked and tasks_done and not approved

        if unlocked:
            ready_count += 1
        done_count += sum(1 for task in section["tasks"] if task["is_done"])
        previous_sections_approved = previous_sections_approved and approved

    total_tasks = sum(len(section["tasks"]) for section in job["sections"])
    job["progress"] = {
        "done": done_count,
        "total": total_tasks,
        "percent": round((done_count / total_tasks) * 100) if total_tasks else 0,
    }
    job["pending_approval_sections"] = [
        section["section_number"] for section in job["sections"] if section["can_approve"]
    ]
    return job


def get_jobs_payload() -> list[dict]:
    with closing(get_db()) as conn:
        return structure_jobs(conn)


def get_section_record(conn: sqlite3.Connection, section_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT s.*, j.job_number, j.product_name FROM sections s JOIN jobs j ON j.id = s.job_id WHERE s.id = ?",
        (section_id,),
    ).fetchone()


def get_section_state(conn: sqlite3.Connection, section_id: int) -> dict | None:
    section = get_section_record(conn, section_id)
    if section is None:
        return None

    previous_sections = conn.execute(
        "SELECT approved_at FROM sections WHERE job_id = ? AND section_number < ? ORDER BY section_number ASC",
        (section["job_id"], section["section_number"]),
    ).fetchall()
    tasks = conn.execute(
        "SELECT id, is_done FROM tasks WHERE section_id = ? ORDER BY task_order ASC",
        (section_id,),
    ).fetchall()
    return {
        "section": section,
        "is_unlocked": all(row["approved_at"] for row in previous_sections),
        "is_complete": all(bool(task["is_done"]) for task in tasks),
        "task_count": len(tasks),
        "approved": bool(section["approved_at"]),
    }


def notify_qa(section_state: dict) -> str:
    settings = email_settings()
    if settings is None:
        return "email-disabled"

    section = section_state["section"]
    app_url = str(settings["app_url"])
    approval_link = f"{app_url}/"
    message = EmailMessage()
    message["Subject"] = (
        f"PCBA approval required: Job {section['job_number']} Section {section['section_number']}"
    )
    message["From"] = settings["sender"]
    message["To"] = settings["recipient"]
    message.set_content(
        "\n".join(
            [
                "A PCBA workflow section is ready for QA approval.",
                "",
                f"Job number: {section['job_number']}",
                f"Product: {section['product_name']}",
                f"Section: {section['section_number']} - {section['title']}",
                "",
                "Open the workflow page to approve:",
                approval_link,
            ]
        )
    )

    try:
        with smtplib.SMTP(settings["host"], settings["port"], timeout=20) as smtp:
            if settings["use_tls"]:
                smtp.starttls()
            if settings["username"]:
                smtp.login(settings["username"], settings["password"])
            smtp.send_message(message)
    except Exception:
        return "failed"

    return "sent"


def refresh_completion_notification(conn: sqlite3.Connection, section_id: int) -> None:
    state = get_section_state(conn, section_id)
    if state is None:
        return

    section = state["section"]
    if state["approved"]:
        return

    if not state["is_complete"]:
        conn.execute(
            "UPDATE sections SET notified_at = NULL, notification_status = NULL WHERE id = ?",
            (section_id,),
        )
        return

    if section["notified_at"]:
        return

    status = notify_qa(state)
    conn.execute(
        "UPDATE sections SET notified_at = ?, notification_status = ? WHERE id = ?",
        (utc_now_iso(), status, section_id),
    )
    add_event(
        conn,
        section["job_id"],
        "section_complete",
        f"Section {section['section_number']} completed and QA notification status: {status}.",
    )


def mark_job_complete_if_needed(conn: sqlite3.Connection, job_id: int) -> None:
    last_section = conn.execute(
        "SELECT approved_at FROM sections WHERE job_id = ? ORDER BY section_number DESC LIMIT 1",
        (job_id,),
    ).fetchone()
    if last_section and last_section["approved_at"]:
        conn.execute(
            "UPDATE jobs SET completed_at = COALESCE(completed_at, ?) WHERE id = ?",
            (utc_now_iso(), job_id),
        )


@app.route("/")
def index():
    return render_template("workflow_dashboard.html")


@app.route("/health")
def health():
    return jsonify({"status": "ok", "timestamp": utc_now_iso()})


@app.route("/api/jobs", methods=["GET"])
def api_list_jobs():
    return jsonify({"jobs": get_jobs_payload()})


@app.route("/api/jobs", methods=["POST"])
def api_create_job():
    data = request.get_json(silent=True) or {}
    job_number = str(data.get("job_number", "")).strip()
    product_name = str(data.get("product_name", "")).strip()
    customer_name = str(data.get("customer_name", "")).strip()
    create_password = str(data.get("create_password", ""))

    if not job_number or not product_name:
        return jsonify({"error": "Job number and product name are required."}), 400
    if not hmac.compare_digest(create_password, job_creation_password()):
        return jsonify({"error": "Job creation password is incorrect."}), 403

    try:
        job_id = create_job(job_number, product_name, customer_name)
    except sqlite3.IntegrityError:
        return jsonify({"error": "Job number already exists."}), 409

    return jsonify({"status": "created", "job_id": job_id}), 201


@app.route("/api/jobs/<int:job_id>", methods=["DELETE"])
def api_delete_job(job_id: int):
    with closing(get_db()) as conn:
        job = conn.execute(
            "SELECT id, job_number, completed_at FROM jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        if job is None:
            return jsonify({"error": "Job not found."}), 404
        if not job["completed_at"]:
            return jsonify({"error": "Only completed jobs can be deleted."}), 409

        conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        conn.commit()

    return jsonify({"status": "deleted", "job_number": job["job_number"]})


@app.route("/api/tasks/<int:task_id>/toggle", methods=["POST"])
def api_toggle_task(task_id: int):
    data = request.get_json(silent=True) or {}
    operator_name = str(data.get("operator_name", "")).strip()
    is_done = bool(data.get("is_done"))
    if not operator_name:
        return jsonify({"error": "Operator name is required."}), 400

    with closing(get_db()) as conn:
        task = conn.execute(
            """
            SELECT t.id, t.name, t.is_done, s.id AS section_id, s.job_id, s.section_number, s.approved_at
            FROM tasks t
            JOIN sections s ON s.id = t.section_id
            WHERE t.id = ?
            """,
            (task_id,),
        ).fetchone()
        if task is None:
            return jsonify({"error": "Task not found."}), 404

        section_state = get_section_state(conn, task["section_id"])
        if section_state is None:
            return jsonify({"error": "Section not found."}), 404
        if not section_state["is_unlocked"]:
            return jsonify({"error": "This section is locked until QA approves the previous section."}), 409
        if section_state["approved"]:
            return jsonify({"error": "Approved sections cannot be modified."}), 409

        done_at = utc_now_iso() if is_done else None
        done_by = operator_name if is_done else None
        conn.execute(
            "UPDATE tasks SET is_done = ?, done_by = ?, done_at = ? WHERE id = ?",
            (1 if is_done else 0, done_by, done_at, task_id),
        )
        action = "completed" if is_done else "reopened"
        add_event(
            conn,
            task["job_id"],
            "task_updated",
            f"{operator_name} {action} Section {task['section_number']} task '{task['name']}'.",
        )
        refresh_completion_notification(conn, task["section_id"])
        conn.commit()

    return jsonify({"status": "updated"})


@app.route("/api/sections/<int:section_id>/approve", methods=["POST"])
def api_approve_section(section_id: int):
    data = request.get_json(silent=True) or {}
    approver_name = str(data.get("approver_name", "")).strip()
    password = str(data.get("password", ""))

    if not approver_name or not password:
        return jsonify({"error": "Approver name and password are required."}), 400
    if not hmac.compare_digest(password, qa_password()):
        return jsonify({"error": "Approval password is incorrect."}), 403

    with closing(get_db()) as conn:
        state = get_section_state(conn, section_id)
        if state is None:
            return jsonify({"error": "Section not found."}), 404
        if not state["is_unlocked"]:
            return jsonify({"error": "This section is still locked."}), 409
        if not state["is_complete"]:
            return jsonify({"error": "All tasks in this section must be completed before approval."}), 409
        if state["approved"]:
            return jsonify({"error": "This section has already been approved."}), 409

        section = state["section"]
        approved_at = utc_now_iso()
        conn.execute(
            "UPDATE sections SET approved_by = ?, approved_at = ? WHERE id = ?",
            (approver_name, approved_at, section_id),
        )
        add_event(
            conn,
            section["job_id"],
            "section_approved",
            f"{approver_name} approved Section {section['section_number']}.",
        )
        mark_job_complete_if_needed(conn, section["job_id"])
        conn.commit()

    return jsonify({"status": "approved"})


@app.post("/api/demo-job")
def api_demo_job():
    data = request.get_json(silent=True) or {}
    create_password = str(data.get("create_password", ""))
    if not hmac.compare_digest(create_password, job_creation_password()):
        return jsonify({"error": "Job creation password is incorrect."}), 403

    timestamp = datetime.now().strftime("%m%d%H%M%S")
    job_id = create_job(f"DEMO-{timestamp}", "Sample PCBA", "Internal")
    return jsonify({"status": "created", "job_id": job_id}), 201


init_db()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5001")), debug=True)