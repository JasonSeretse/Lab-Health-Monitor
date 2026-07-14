"""
BAC Lab Monitor — Backend Server
Botswana School of Business Sciences, ICT Department
This Flask application serves as the backend for the BAC Lab Monitor dashboard. It provides API endpoints for lab PCs to report their health status, and for the dashboard to retrieve aggregated data and alerts. The server uses SQLite for data storage and includes a background thread to mark devices as offline if they haven't reported within a specified time frame.
"""

import json
import os
import sqlite3
import time
import threading
from datetime import datetime, timedelta
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS

# ── Config ────────────────────────────────────────────────────────────────────
DB_PATH          = "bac_monitor.db"
OFFLINE_AFTER_S  = 120      # Mark device offline if no report for 2 min
PORT             = 5000
ANTHROPIC_KEY    = os.environ.get("ANTHROPIC_API_KEY", "")   # Optional AI recs

# ── Projector config (PJLink or SNMP — extend as needed) ──────────────────────
# Add your projectors here: { lab_name: { ip, name } }
PROJECTORS = {
    "Lab1":    {"ip": "192.168.1.201", "name": "Epson EB-X51 — Lab 1"},
    "Lab2":    {"ip": "192.168.1.202", "name": "Epson EB-X51 — Lab 2"},
    "Lab3":    {"ip": "192.168.1.203", "name": "BenQ MX505 — Lab 3"},
    "StaffLab":{"ip": "192.168.1.204", "name": "Epson EB-S41 — Staff Lab"},
}

# ── Flask app ─────────────────────────────────────────────────────────────────
app = Flask(__name__, static_folder="dashboard")
CORS(app)

# ── Database ──────────────────────────────────────────────────────────────────
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS device_reports (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id    TEXT NOT NULL,
            lab_name     TEXT NOT NULL,
            timestamp    TEXT NOT NULL,
            status       TEXT NOT NULL,
            cpu_percent  REAL,
            ram_percent  REAL,
            ram_used_mb  INTEGER,
            ram_total_mb INTEGER,
            disk_percent REAL,
            disk_used_gb REAL,
            disk_total_gb REAL,
            uptime_min   INTEGER,
            logged_user  TEXT,
            ip_address   TEXT,
            os_version   TEXT,
            agent_ver    TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS projector_reports (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            lab_name    TEXT NOT NULL,
            proj_name   TEXT,
            ip_address  TEXT,
            timestamp   TEXT NOT NULL,
            status      TEXT NOT NULL,
            lamp_hours  INTEGER,
            temperature REAL,
            input_signal TEXT,
            error_code  TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id   TEXT,
            lab_name    TEXT,
            alert_type  TEXT,
            severity    TEXT,
            message     TEXT,
            recommendation TEXT,
            created_at  TEXT,
            resolved    INTEGER DEFAULT 0
        )
    """)
    # Index for fast latest-per-device queries
    c.execute("CREATE INDEX IF NOT EXISTS idx_device_ts ON device_reports(device_id, timestamp DESC)")
    conn.commit()
    conn.close()

# ── Alert generation ──────────────────────────────────────────────────────────
RECOMMENDATIONS = {
    "high_cpu": "Remote into the PC and end the runaway process via Task Manager, or restart remotely using 'shutdown /r /m \\\\{device}'.",
    "high_ram": "Check for memory leaks or excessive browser tabs. Consider restarting the session or increasing virtual memory.",
    "high_disk": "Run Disk Cleanup remotely (cleanmgr /d C:) or redirect student saves to the network share (\\\\fileserver\\students).",
    "offline":  "Verify physical power state. Try Wake-on-LAN: Send-WolPacket -MacAddress <MAC>. If unresponsive, visit the lab.",
    "projector_fault": "Check HDMI/VGA source input selection, cycle projector power via wall switch, and verify lamp status in the projector menu.",
    "high_temp": "Ensure projector vents are unobstructed. Clean filter if lamp hours exceed 500. Let cool for 30 minutes before restarting.",
}

def create_alert(device_id, lab_name, alert_type, severity, message):
    rec = RECOMMENDATIONS.get(alert_type, "Investigate the device manually.")
    conn = get_db()
    # Avoid duplicate unresolved alerts
    existing = conn.execute(
        "SELECT id FROM alerts WHERE device_id=? AND alert_type=? AND resolved=0",
        (device_id, alert_type)
    ).fetchone()
    if not existing:
        conn.execute(
            "INSERT INTO alerts (device_id,lab_name,alert_type,severity,message,recommendation,created_at) VALUES (?,?,?,?,?,?,?)",
            (device_id, lab_name, alert_type, severity, message, rec, datetime.now().isoformat())
        )
        conn.commit()
    conn.close()

def resolve_alerts(device_id, alert_type):
    conn = get_db()
    conn.execute("UPDATE alerts SET resolved=1 WHERE device_id=? AND alert_type=? AND resolved=0", (device_id, alert_type))
    conn.commit()
    conn.close()

def process_alerts(report):
    did  = report["device_id"]
    lab  = report["lab_name"]
    cpu  = report.get("cpu_percent", 0) or 0
    ramp = report.get("ram", {}).get("percent", 0) or 0
    dkp  = report.get("disk", {}).get("percent", 0) or 0

    if cpu > 90:
        create_alert(did, lab, "high_cpu", "warning", f"{did}: CPU at {cpu}% for extended period")
    else:
        resolve_alerts(did, "high_cpu")

    if ramp > 90:
        create_alert(did, lab, "high_ram", "warning", f"{did}: RAM usage at {ramp}%")
    else:
        resolve_alerts(did, "high_ram")

    if dkp > 90:
        create_alert(did, lab, "high_disk", "critical" if dkp > 95 else "warning",
                     f"{did}: C: drive at {dkp}% — students may be unable to save work")
    else:
        resolve_alerts(did, "high_disk")

# ── API Routes ────────────────────────────────────────────────────────────────

@app.route("/api/device/report", methods=["POST"])
def receive_report():
    """Receive a health report from a lab PC agent."""
    data = request.get_json(silent=True)
    if not data or "device_id" not in data:
        return jsonify({"error": "Invalid payload"}), 400

    conn = get_db()
    conn.execute("""
        INSERT INTO device_reports
        (device_id,lab_name,timestamp,status,cpu_percent,ram_percent,ram_used_mb,ram_total_mb,
         disk_percent,disk_used_gb,disk_total_gb,uptime_min,logged_user,ip_address,os_version,agent_ver)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        data["device_id"],
        data.get("lab_name", "Unknown"),
        data.get("timestamp", datetime.now().isoformat()),
        data.get("status", "ok"),
        data.get("cpu_percent"),
        data.get("ram", {}).get("percent"),
        data.get("ram", {}).get("used_mb"),
        data.get("ram", {}).get("total_mb"),
        data.get("disk", {}).get("percent"),
        data.get("disk", {}).get("used_gb"),
        data.get("disk", {}).get("total_gb"),
        data.get("uptime_min"),
        data.get("logged_user"),
        data.get("ip_address"),
        data.get("os_version"),
        data.get("agent_ver"),
    ))
    conn.commit()
    conn.close()

    process_alerts(data)
    return jsonify({"ok": True}), 200


@app.route("/api/labs", methods=["GET"])
def get_labs():
    """Return current health state of all labs."""
    conn  = get_db()
    cutoff = (datetime.now() - timedelta(seconds=OFFLINE_AFTER_S)).isoformat()

    # Latest report per device
    rows = conn.execute("""
        SELECT r.*
        FROM device_reports r
        INNER JOIN (
            SELECT device_id, MAX(timestamp) AS ts FROM device_reports GROUP BY device_id
        ) latest ON r.device_id = latest.device_id AND r.timestamp = latest.ts
    """).fetchall()

    labs = {}
    for row in rows:
        lab = row["lab_name"]
        if lab not in labs:
            labs[lab] = {"name": lab, "devices": []}

        status = row["status"]
        if row["timestamp"] < cutoff:
            status = "offline"

        labs[lab]["devices"].append({
            "device_id":   row["device_id"],
            "status":      status,
            "cpu":         row["cpu_percent"],
            "ram_pct":     row["ram_percent"],
            "disk_pct":    row["disk_percent"],
            "uptime_min":  row["uptime_min"],
            "logged_user": row["logged_user"],
            "ip":          row["ip_address"],
            "last_seen":   row["timestamp"],
        })

    # Projector data
    proj_rows = conn.execute("""
        SELECT p.*
        FROM projector_reports p
        INNER JOIN (
            SELECT lab_name, MAX(timestamp) AS ts FROM projector_reports GROUP BY lab_name
        ) latest ON p.lab_name = latest.lab_name AND p.timestamp = latest.ts
    """).fetchall()

    proj_map = {r["lab_name"]: dict(r) for r in proj_rows}

    # Compute lab-level status
    result = []
    for lab_name, lab in labs.items():
        statuses = [d["status"] for d in lab["devices"]]
        if "offline" in statuses or "critical" in statuses:
            lab_status = "critical"
        elif "warning" in statuses:
            lab_status = "warning"
        else:
            lab_status = "ok"

        proj = proj_map.get(lab_name, {})
        result.append({
            "lab_name":  lab_name,
            "status":    lab_status,
            "devices":   lab["devices"],
            "projector": {
                "status":      proj.get("status", "unknown"),
                "lamp_hours":  proj.get("lamp_hours"),
                "temperature": proj.get("temperature"),
                "input_signal":proj.get("input_signal"),
                "error_code":  proj.get("error_code"),
                "last_seen":   proj.get("timestamp"),
            }
        })

    conn.close()
    return jsonify(result)


@app.route("/api/alerts", methods=["GET"])
def get_alerts():
    """Return unresolved alerts."""
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM alerts WHERE resolved=0 ORDER BY created_at DESC LIMIT 50"
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/summary", methods=["GET"])
def get_summary():
    """Return high-level counts for the top summary bar."""
    conn   = get_db()
    cutoff = (datetime.now() - timedelta(seconds=OFFLINE_AFTER_S)).isoformat()

    rows = conn.execute("""
        SELECT r.status, r.timestamp
        FROM device_reports r
        INNER JOIN (
            SELECT device_id, MAX(timestamp) AS ts FROM device_reports GROUP BY device_id
        ) latest ON r.device_id = latest.device_id AND r.timestamp = latest.ts
    """).fetchall()

    total = len(rows)
    offline  = sum(1 for r in rows if r["timestamp"] < cutoff)
    issues   = sum(1 for r in rows if r["status"] in ("warning","critical") and r["timestamp"] >= cutoff)
    online   = total - offline - issues

    conn.close()
    return jsonify({"total": total, "online": online, "issues": issues, "offline": offline})


@app.route("/api/projector/report", methods=["POST"])
def receive_projector_report():
    """Receive projector health data (called by projector polling script)."""
    data = request.get_json(silent=True)
    if not data or "lab_name" not in data:
        return jsonify({"error": "Invalid payload"}), 400

    conn = get_db()
    conn.execute("""
        INSERT INTO projector_reports
        (lab_name,proj_name,ip_address,timestamp,status,lamp_hours,temperature,input_signal,error_code)
        VALUES (?,?,?,?,?,?,?,?,?)
    """, (
        data["lab_name"],
        data.get("proj_name"),
        data.get("ip_address"),
        data.get("timestamp", datetime.now().isoformat()),
        data.get("status", "unknown"),
        data.get("lamp_hours"),
        data.get("temperature"),
        data.get("input_signal"),
        data.get("error_code"),
    ))
    conn.commit()
    conn.close()

    if data.get("status") in ("fault","critical"):
        create_alert(f"PROJ-{data['lab_name']}", data["lab_name"],
                     "projector_fault", "critical",
                     f"Projector fault in {data['lab_name']}: {data.get('error_code','Unknown error')}")
    return jsonify({"ok": True}), 200


@app.route("/api/device/<device_id>/history", methods=["GET"])
def device_history(device_id):
    """Return last 60 data points for a specific device (for sparklines)."""
    conn = get_db()
    rows = conn.execute(
        "SELECT timestamp,cpu_percent,ram_percent,disk_percent FROM device_reports WHERE device_id=? ORDER BY timestamp DESC LIMIT 60",
        (device_id,)
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in reversed(rows)])


# ── Serve dashboard ───────────────────────────────────────────────────────────
@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def serve_dashboard(path):
    if path and os.path.exists(os.path.join(app.static_folder, path)):
        return send_from_directory(app.static_folder, path)
    return send_from_directory(app.static_folder, "index.html")


# ── Background: mark offline devices ─────────────────────────────────────────
def offline_watcher():
    while True:
        time.sleep(30)
        try:
            conn   = get_db()
            cutoff = (datetime.now() - timedelta(seconds=OFFLINE_AFTER_S)).isoformat()
            stale  = conn.execute("""
                SELECT r.device_id, r.lab_name FROM device_reports r
                INNER JOIN (
                    SELECT device_id, MAX(timestamp) AS ts FROM device_reports GROUP BY device_id
                ) latest ON r.device_id=latest.device_id AND r.timestamp=latest.ts
                WHERE r.timestamp < ?
            """, (cutoff,)).fetchall()
            conn.close()
            for row in stale:
                create_alert(row["device_id"], row["lab_name"], "offline", "warning",
                             f"{row['device_id']} has not reported for over 2 minutes")
        except Exception as e:
            print(f"[watcher] Error: {e}")

threading.Thread(target=offline_watcher, daemon=True).start()


if __name__ == "__main__":
    init_db()
    print(f"\n{'='*50}")
    print(f"  BAC Lab Monitor Server")
    print(f"  Running on http://0.0.0.0:{PORT}")
    print(f"  Dashboard: http://localhost:{PORT}")
    print(f"{'='*50}\n")
    app.run(host="0.0.0.0", port=PORT, debug=False)
