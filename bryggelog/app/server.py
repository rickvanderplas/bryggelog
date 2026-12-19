#!/usr/bin/env python3
"""Bryggelog: Home Assistant app (ingress) for batches and readings.

Standard library only. Data lives in SQLite under $DATA_DIR (/data in HA).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import date, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
DB_PATH = DATA_DIR / "bryggelog.db"
STATIC_DIR = Path(__file__).parent / "static"
PORT = int(os.environ.get("PORT", "8099"))
# In HA all traffic arrives through the Supervisor's ingress proxy.
ALLOWED_CLIENT = os.environ.get("ALLOWED_CLIENT", "").strip()

ABV_FACTOR = 131.25
STABLE_TOLERANCE = 0.001
STABLE_PERIOD = timedelta(days=3) - timedelta(hours=2)
MAX_BODY = 64 * 1024

TYPES = ("cider", "beer", "mead", "wine", "other")
STATUSES = ("active", "done", "bottled")

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    type        TEXT NOT NULL DEFAULT 'cider',
    start_date  TEXT NOT NULL,
    volume_l    REAL,
    yeast       TEXT,
    og          REAL NOT NULL,
    status      TEXT NOT NULL DEFAULT 'active',
    notes       TEXT,
    created_at  TEXT NOT NULL,
    end_date    TEXT,
    fg          REAL
);
CREATE TABLE IF NOT EXISTS measurements (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id    INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    measured_at TEXT NOT NULL,
    sg          REAL NOT NULL,
    temp_c      REAL,
    note        TEXT
);
CREATE INDEX IF NOT EXISTS idx_measurements_batch
    ON measurements (batch_id, measured_at);
"""


class ValidationError(ValueError):
    pass


# --------------------------------------------------------------------------- db

def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        # Migrations for databases created by older versions.
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(batches)")}
        if "end_date" not in cols:
            conn.execute("ALTER TABLE batches ADD COLUMN end_date TEXT")
        if "fg" not in cols:
            conn.execute("ALTER TABLE batches ADD COLUMN fg REAL")
        # Finished batches from 0.1.x have no end date yet: use the last reading.
        conn.execute(
            "UPDATE batches SET end_date = max(start_date, COALESCE("
            "(SELECT date(max(measured_at)) FROM measurements m WHERE m.batch_id = batches.id), "
            "date('now', 'localtime'))) "
            "WHERE status != 'active' AND end_date IS NULL"
        )


# ------------------------------------------------------------------- validation

def parse_sg(value, field: str = "SG") -> float:
    """Accepts 1.050, 1,050, 1050 and 50 (gravity points/Oechsle) -> 1.050."""
    if value is None or str(value).strip() == "":
        raise ValidationError(f"{field} is required")
    try:
        v = float(str(value).strip().replace(",", "."))
    except ValueError:
        raise ValidationError(f"{field} is not a number") from None
    if 0.9 <= v <= 1.3:
        sg = v
    elif 900 <= v <= 1300:
        sg = v / 1000
    elif -100 <= v < 300:
        sg = 1 + v / 1000
    else:
        raise ValidationError(f"{field} out of range")
    if not 0.95 <= sg <= 1.2:
        raise ValidationError(f"{field} out of range (0.950-1.200)")
    return round(sg, 4)


def opt_float(value, field: str, lo: float, hi: float) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        v = float(str(value).strip().replace(",", "."))
    except ValueError:
        raise ValidationError(f"{field} is not a number") from None
    if not lo <= v <= hi:
        raise ValidationError(f"{field} out of range ({lo}-{hi})")
    return v


def opt_text(value, field: str, max_len: int) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if len(text) > max_len:
        raise ValidationError(f"{field} is too long (max {max_len})")
    return text or None


def req_choice(value, field: str, choices: tuple[str, ...]) -> str:
    if value not in choices:
        raise ValidationError(f"{field} must be one of {', '.join(choices)}")
    return value


def parse_date(value, field: str) -> str:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ValidationError(f"{field} must be YYYY-MM-DD") from None


def parse_datetime(value, field: str) -> str:
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        raise ValidationError(f"{field} is not a valid date/time") from None
    return dt.replace(tzinfo=None, second=0, microsecond=0).isoformat(timespec="minutes")


def validate_batch(data: dict) -> dict:
    name = opt_text(data.get("name"), "Name", 100)
    if not name:
        raise ValidationError("Name is required")
    return {
        "name": name,
        "type": req_choice(data.get("type", "cider"), "Type", TYPES),
        "start_date": parse_date(data.get("start_date"), "Start date"),
        "volume_l": opt_float(data.get("volume_l"), "Volume", 0.1, 10000),
        "yeast": opt_text(data.get("yeast"), "Yeast", 100),
        "og": parse_sg(data.get("og"), "Original gravity (OG)"),
        "status": req_choice(data.get("status", "active"), "Status", STATUSES),
        "notes": opt_text(data.get("notes"), "Notes", 2000),
    }


FINISHED_STATUSES = tuple(s for s in STATUSES if s != "active")


def validate_finish(data: dict, batch: sqlite3.Row) -> dict:
    end_date = parse_date(data.get("end_date") or date.today().isoformat(), "End date")
    if end_date < batch["start_date"]:
        raise ValidationError("End date cannot be before the start date")
    fg_raw = data.get("fg")
    fg = None if fg_raw is None or str(fg_raw).strip() == "" else parse_sg(fg_raw, "Final gravity (FG)")
    if fg is not None and fg > batch["og"]:
        raise ValidationError("Final gravity cannot be higher than OG")
    return {
        "status": req_choice(data.get("status", "done"), "Status", FINISHED_STATUSES),
        "end_date": end_date,
        "fg": fg,
    }


def validate_measurement(data: dict) -> dict:
    return {
        "measured_at": parse_datetime(data.get("measured_at"), "Time"),
        "sg": parse_sg(data.get("sg")),
        "temp_c": opt_float(data.get("temp_c"), "Temperature", -10, 60),
        "note": opt_text(data.get("note"), "Note", 500),
    }


# ------------------------------------------------------------------------ stats

def compute_stats(batch: sqlite3.Row, measurements: list[sqlite3.Row]) -> dict:
    og = batch["og"]
    if batch["fg"] is not None:
        current = batch["fg"]
    else:
        current = measurements[-1]["sg"] if measurements else og
    abv = max(0.0, (og - current) * ABV_FACTOR)
    attenuation = (og - current) / (og - 1) * 100 if og > 1 else None

    # Stable: the latest readings stay within 0.001 of each other for >= ~3 days.
    stable = False
    if len(measurements) >= 2:
        last_t = datetime.fromisoformat(measurements[-1]["measured_at"])
        lo = hi = current
        for m in reversed(measurements[:-1]):
            lo, hi = min(lo, m["sg"]), max(hi, m["sg"])
            if hi - lo > STABLE_TOLERANCE:
                break
            if last_t - datetime.fromisoformat(m["measured_at"]) >= STABLE_PERIOD:
                stable = True
                break

    return {
        "current_sg": current,
        "abv": round(abv, 2),
        "attenuation": round(attenuation, 1) if attenuation is not None else None,
        "measurement_count": len(measurements),
        "last_measured_at": measurements[-1]["measured_at"] if measurements else None,
        "stable": stable,
        "days": days_between(batch["start_date"], batch["end_date"]),
    }


def days_between(start: str, end: str | None) -> int:
    """Inclusive day count; runs until today while the batch is active."""
    last = date.fromisoformat(end) if end else date.today()
    return max(1, (last - date.fromisoformat(start)).days + 1)


def batch_payload(conn: sqlite3.Connection, batch: sqlite3.Row, with_measurements: bool) -> dict:
    rows = conn.execute(
        "SELECT * FROM measurements WHERE batch_id = ? ORDER BY measured_at, id",
        (batch["id"],),
    ).fetchall()
    out = dict(batch)
    out["stats"] = compute_stats(batch, rows)
    if with_measurements:
        out["measurements"] = [dict(r) for r in rows]
    return out


# ---------------------------------------------------------------------- handler

ROUTES = [
    ("GET", re.compile(r"^/api/batches$"), "list_batches"),
    ("POST", re.compile(r"^/api/batches$"), "create_batch"),
    ("GET", re.compile(r"^/api/batches/(\d+)$"), "get_batch"),
    ("PUT", re.compile(r"^/api/batches/(\d+)$"), "update_batch"),
    ("DELETE", re.compile(r"^/api/batches/(\d+)$"), "delete_batch"),
    ("POST", re.compile(r"^/api/batches/(\d+)/finish$"), "finish_batch"),
    ("POST", re.compile(r"^/api/batches/(\d+)/reopen$"), "reopen_batch"),
    ("POST", re.compile(r"^/api/batches/(\d+)/measurements$"), "add_measurement"),
    ("DELETE", re.compile(r"^/api/measurements/(\d+)$"), "delete_measurement"),
]


class HttpError(Exception):
    def __init__(self, status: HTTPStatus, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class Handler(BaseHTTPRequestHandler):
    server_version = "Bryggelog"

    def log_message(self, fmt, *args):  # compact log to stdout
        print(f"{self.address_string()} {fmt % args}", flush=True)

    # -- plumbing
    def _send(self, status: HTTPStatus, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: HTTPStatus, data) -> None:
        self._send(status, json.dumps(data).encode(), "application/json; charset=utf-8")

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise HttpError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request too large")
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            raise HttpError(HTTPStatus.BAD_REQUEST, "Invalid JSON") from None
        if not isinstance(data, dict):
            raise HttpError(HTTPStatus.BAD_REQUEST, "JSON object expected")
        return data

    def _dispatch(self) -> None:
        if ALLOWED_CLIENT and self.client_address[0] != ALLOWED_CLIENT:
            self._json(HTTPStatus.FORBIDDEN, {"error": "Only reachable through Home Assistant ingress"})
            return
        path = urlparse(self.path).path
        try:
            if self.command in ("GET", "HEAD") and path in ("/", "/index.html"):
                body = (STATIC_DIR / "index.html").read_bytes()
                self._send(HTTPStatus.OK, body, "text/html; charset=utf-8")
                return
            for method, pattern, name in ROUTES:
                match = pattern.match(path)
                if match and method == self.command:
                    getattr(self, name)(*(int(g) for g in match.groups()))
                    return
            raise HttpError(HTTPStatus.NOT_FOUND, "Not found")
        except ValidationError as exc:
            self._json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": str(exc)})
        except HttpError as exc:
            self._json(exc.status, {"error": exc.message})
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR {self.command} {path}: {exc!r}", flush=True)
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Internal error"})

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = _dispatch

    # -- helpers
    @staticmethod
    def _get_batch_row(conn: sqlite3.Connection, batch_id: int) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
        if row is None:
            raise HttpError(HTTPStatus.NOT_FOUND, "Batch not found")
        return row

    # -- endpoints
    def list_batches(self) -> None:
        with connect() as conn:
            rows = conn.execute(
                "SELECT * FROM batches ORDER BY "
                "CASE status WHEN 'active' THEN 0 WHEN 'done' THEN 1 ELSE 2 END, "
                "start_date DESC, id DESC"
            ).fetchall()
            self._json(HTTPStatus.OK, [batch_payload(conn, r, False) for r in rows])

    def get_batch(self, batch_id: int) -> None:
        with connect() as conn:
            row = self._get_batch_row(conn, batch_id)
            self._json(HTTPStatus.OK, batch_payload(conn, row, True))

    def create_batch(self) -> None:
        data = validate_batch(self._body())
        with connect() as conn:
            cur = conn.execute(
                "INSERT INTO batches (name, type, start_date, volume_l, yeast, og, status, notes, created_at, end_date) "
                "VALUES (:name, :type, :start_date, :volume_l, :yeast, :og, :status, :notes, :created_at, :end_date)",
                {
                    **data,
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                    "end_date": None if data["status"] == "active" else max(date.today().isoformat(), data["start_date"]),
                },
            )
            row = self._get_batch_row(conn, cur.lastrowid)
            self._json(HTTPStatus.CREATED, batch_payload(conn, row, True))

    def update_batch(self, batch_id: int) -> None:
        data = validate_batch(self._body())
        with connect() as conn:
            old = self._get_batch_row(conn, batch_id)
            if data["status"] == "active":
                end_date, fg = None, None
            else:
                end_date = old["end_date"] or date.today().isoformat()
                end_date = max(end_date, data["start_date"])
                fg = old["fg"] if old["fg"] is None or old["fg"] <= data["og"] else None
            conn.execute(
                "UPDATE batches SET name=:name, type=:type, start_date=:start_date, volume_l=:volume_l, "
                "yeast=:yeast, og=:og, status=:status, notes=:notes, end_date=:end_date, fg=:fg WHERE id=:id",
                {**data, "end_date": end_date, "fg": fg, "id": batch_id},
            )
            row = self._get_batch_row(conn, batch_id)
            self._json(HTTPStatus.OK, batch_payload(conn, row, True))

    def delete_batch(self, batch_id: int) -> None:
        with connect() as conn:
            self._get_batch_row(conn, batch_id)
            conn.execute("DELETE FROM batches WHERE id = ?", (batch_id,))
        self._json(HTTPStatus.OK, {"deleted": batch_id})

    def finish_batch(self, batch_id: int) -> None:
        body = self._body()
        with connect() as conn:
            batch = self._get_batch_row(conn, batch_id)
            if batch["status"] != "active":
                raise HttpError(HTTPStatus.CONFLICT, "Batch is already finished")
            data = validate_finish(body, batch)
            conn.execute(
                "UPDATE batches SET status=:status, end_date=:end_date, fg=:fg WHERE id=:id",
                {**data, "id": batch_id},
            )
            row = self._get_batch_row(conn, batch_id)
            self._json(HTTPStatus.OK, batch_payload(conn, row, True))

    def reopen_batch(self, batch_id: int) -> None:
        with connect() as conn:
            batch = self._get_batch_row(conn, batch_id)
            if batch["status"] == "active":
                raise HttpError(HTTPStatus.CONFLICT, "Batch is already active")
            conn.execute(
                "UPDATE batches SET status='active', end_date=NULL, fg=NULL WHERE id=?", (batch_id,)
            )
            row = self._get_batch_row(conn, batch_id)
            self._json(HTTPStatus.OK, batch_payload(conn, row, True))

    def add_measurement(self, batch_id: int) -> None:
        data = validate_measurement(self._body())
        with connect() as conn:
            self._get_batch_row(conn, batch_id)
            conn.execute(
                "INSERT INTO measurements (batch_id, measured_at, sg, temp_c, note) "
                "VALUES (:batch_id, :measured_at, :sg, :temp_c, :note)",
                {**data, "batch_id": batch_id},
            )
            row = self._get_batch_row(conn, batch_id)
            self._json(HTTPStatus.CREATED, batch_payload(conn, row, True))

    def delete_measurement(self, measurement_id: int) -> None:
        with connect() as conn:
            row = conn.execute(
                "SELECT batch_id FROM measurements WHERE id = ?", (measurement_id,)
            ).fetchone()
            if row is None:
                raise HttpError(HTTPStatus.NOT_FOUND, "Reading not found")
            conn.execute("DELETE FROM measurements WHERE id = ?", (measurement_id,))
            batch = self._get_batch_row(conn, row["batch_id"])
            self._json(HTTPStatus.OK, batch_payload(conn, batch, True))


def main() -> None:
    init_db()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Bryggelog listening on :{PORT}, data in {DB_PATH}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
