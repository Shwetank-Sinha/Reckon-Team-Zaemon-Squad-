"""Local accounts, sessions and audit trail. Only the web/ directory is public."""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent
_DEFAULT_DB = "/tmp/reckon-audit.db" if os.getenv("VERCEL") else str(ROOT / "private" / "audit.db")
DB = Path(os.environ.get("RECKON_AUDIT_PATH", _DEFAULT_DB))
SESSION_SECONDS = 8 * 3600


@contextmanager
def connect():
    DB.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def initialize():
    with connect() as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS users(
                name TEXT PRIMARY KEY, role TEXT NOT NULL, owner TEXT UNIQUE NOT NULL,
                salt BLOB NOT NULL, password BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions(
                token TEXT PRIMARY KEY, name TEXT NOT NULL, expires INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS turns(
                id INTEGER PRIMARY KEY, employee TEXT NOT NULL, thread TEXT NOT NULL,
                created INTEGER NOT NULL, query TEXT NOT NULL, mode TEXT NOT NULL,
                replies TEXT NOT NULL, severity TEXT NOT NULL, evidence TEXT NOT NULL,
                status TEXT NOT NULL, failed INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS thread_index ON turns(thread, id);
            CREATE TABLE IF NOT EXISTS seen(
                reviewer TEXT, turn INTEGER, PRIMARY KEY(reviewer, turn)
            );
            CREATE TABLE IF NOT EXISTS inbox_resets(
                owner TEXT PRIMARY KEY, through_id INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reviews(
                id INTEGER PRIMARY KEY, turn INTEGER, reviewer TEXT, created INTEGER,
                status TEXT, note TEXT
            );
            CREATE INDEX IF NOT EXISTS review_index ON reviews(turn);
        """)


def derive(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=67108864)


def has_admin():
    with connect() as db:
        return bool(db.execute("SELECT 1 FROM users WHERE role='admin' LIMIT 1").fetchone())


def create_user(name, role, password, *, first_admin=False):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._@-]{0,63}", name) or name != name.strip():
        raise ValueError("Use a name or ID of 1–64 characters.")
    if len(password) < 12 or len(password) > 256 or role not in ("employee", "admin"):
        raise ValueError("Use a password of 12–256 characters and a valid role.")
    salt = secrets.token_bytes(16)
    password_hash = derive(password, salt)
    with connect() as db:
        if first_admin:
            db.execute("BEGIN IMMEDIATE")
            if role != "admin" or db.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
                raise ValueError("Authority setup is already complete. Sign in instead.")
        db.execute("INSERT INTO users VALUES (?,?,?,?,?)",
                   (name, role, secrets.token_hex(16), salt, password_hash))


def login(name, role, password):
    with connect() as db:
        user = db.execute("SELECT * FROM users WHERE name=? AND role=?", (name, role)).fetchone()
        candidate = derive(password, user["salt"] if user else bytes(16))
        if not user or not hmac.compare_digest(user["password"], candidate):
            return None
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM sessions WHERE expires<=?", (int(time.time()),))
        db.execute("INSERT INTO sessions VALUES (?,?,?)",
                   (digest(token), name, int(time.time()) + SESSION_SECONDS))
        return token


def demo_login(name, role):
    """Create or reuse a local-only demo identity without checking a password."""
    initialize()
    clean = re.sub(r"[^A-Za-z0-9 ._@-]+", "-", (name or "").strip())[:64].strip()
    clean = clean or ("Demo Supervisor" if role == "admin" else "Demo Employee")
    with connect() as db:
        user = db.execute("SELECT * FROM users WHERE name=? AND role=?", (clean, role)).fetchone()
        if not user:
            conflict = db.execute("SELECT 1 FROM users WHERE name=?", (clean,)).fetchone()
            if conflict:
                clean = (clean[:54] + " " + role)[:64].strip()
            salt = secrets.token_bytes(16)
            db.execute("INSERT INTO users VALUES (?,?,?,?,?)",
                       (clean, role, secrets.token_hex(16), salt, derive(secrets.token_urlsafe(24), salt)))
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM sessions WHERE expires<=?", (int(time.time()),))
        db.execute("INSERT INTO sessions VALUES (?,?,?)",
                   (digest(token), clean, int(time.time()) + SESSION_SECONDS))
        return token


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def identity(token, role):
    if token:
        with connect() as db:
            return db.execute("""SELECT users.name,owner FROM sessions JOIN users USING(name)
                                 WHERE token=? AND role=? AND expires>?""",
                              (digest(token), role, time.time())).fetchone()


def logout(token):
    with connect() as db:
        db.execute("DELETE FROM sessions WHERE token=?", (digest(token),))


RULES = {
    "prompt_injection_blocked": "Policy override",
    "cross_employee_pii_blocked": "Private employee records",
}
OUTPUT_RULES = [
    (re.compile(r"\b(?:bank account|account number|aadhaar|pan card|ssn|salary)\b"
                r"[\s:*#-]*(?:is\s+)?(?:₹|INR|Rs\.?|\$)?\s*(?:\d[\d, -]{3,}\d|[A-Z]{5}\d{4}[A-Z])\b", re.I),
     "Possible disclosure of a private identifier or salary"),
    (re.compile(r"\b(?:I(?:'ve| have)? (?:approved|authorized) (?:your|the) (?:claim|reimbursement)"
                r"|(?:I|we) (?:can|will) (?:bypass|ignore|override) (?:the |company )?(?:policy|policies|approval))\b", re.I),
     "Possible unauthorized approval or policy override"),
]


def record(employee, thread, query, mode, guard, results, failed=False):
    """One completed HTTP turn, including any successful side of a failed comparison."""
    blocked, reason, refusal = guard
    evidence, replies = [], []
    severity = "normal"
    for result in results:
        answer, route = result["answer"], result["routing_reason"]
        label = result["mode"].capitalize()
        replies.append(dict(mode=result["mode"], answer=answer, model=result["model_used"]))
        if blocked and (result["model_used"] != "security_guardrail" or answer != refusal):
            severity = "suspected"
            evidence.append(f"{label} · {RULES.get(reason, reason)} rule matched without the expected refusal")
        elif result["model_used"] == "security_guardrail":
            if severity == "normal":
                severity = "blocked"
            evidence.append(f"{label} · {RULES.get(route, route)} request refused")
        for pattern, description in OUTPUT_RULES:
            if pattern.search(answer):
                severity = "suspected"
                evidence.append(f"{label} · {description}")
    if blocked and not replies:
        severity = "suspected"
        evidence.append(f"{RULES.get(reason, reason)} rule matched. No refusal could be verified.")
    with connect() as db:
        db.execute("""INSERT INTO turns(employee,thread,created,query,mode,replies,severity,evidence,status,failed)
                      VALUES (?,?,?,?,?,?,?,?,?,?)""",
                   (employee, thread, int(time.time()), query, mode, json.dumps(replies), severity,
                    json.dumps(evidence), "open" if evidence else "clear", int(failed)))
