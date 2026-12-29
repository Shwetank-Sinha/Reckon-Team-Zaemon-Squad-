"""Role-specific sessions and local review inbox."""
import json
import os
import sqlite3
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import store

router = APIRouter()
WEB = store.ROOT / "web"
Role = Literal["employee", "admin"]
PUBLIC_ACCESS = os.getenv("RECKON_PUBLIC_ACCESS", "").strip().lower() in {"1", "true", "yes", "on"} or bool(os.getenv("VERCEL"))


class Credentials(BaseModel):
    name: str = Field(max_length=64)
    password: str = Field(max_length=256)


def cookie_name(request, role):
    return ("reckon_offline_" if request.app.state.offline else "reckon_") + role


def account(request, role):
    identity = store.identity(request.cookies.get(cookie_name(request, role)), role)
    if identity or not PUBLIC_ACCESS:
        return identity
    # Public Vercel demos still need an owner for scoped ledger/cache queries.
    # These identities are deliberately shared demo scopes, never real accounts.
    return {"name": "Public Supervisor" if role == "admin" else "Public Employee",
            "owner": "public-" + role}


def admin(request: Request):
    user = account(request, "admin")
    if not user:
        raise HTTPException(401, "Authority sign-in required.")
    return user


def employee(request: Request):
    user = account(request, "employee")
    if not user:
        raise HTTPException(401, "Employee sign-in required.")
    return user


@router.get("/authority")
def dashboard(request: Request):
    if not account(request, "admin"):
        return RedirectResponse("/login/admin")
    return FileResponse(WEB / "inbox.html")


@router.get("/showcase")
def showcase():
    """Project hub with links to the employee and supervisor experiences."""
    return FileResponse(WEB / "showcase.html")


@router.get("/login/{role}")
def login_form(role: Role):
    if PUBLIC_ACCESS:
        return RedirectResponse("/authority" if role == "admin" else "/")
    return FileResponse(WEB / "login.html")


def local_setup(request: Request):
    return (request.app.state.offline and request.client is not None
            and request.client.host == "127.0.0.1" and request.url.hostname in ("127.0.0.1", "localhost"))


def local_demo_login(request: Request):
    return (
        request.client is not None
        and request.client.host in ("127.0.0.1", "::1")
        and request.url.hostname in ("127.0.0.1", "localhost")
    )


@router.get("/auth/info")
def info(request: Request):
    return {"offline": request.app.state.offline, "setup": local_setup(request) and not store.has_admin(),
            "demo_auth": local_demo_login(request)}


@router.post("/auth/{role}/create")
def create(role: Role, credentials: Credentials, request: Request):
    if role == "admin":
        if not local_setup(request):
            raise HTTPException(403, "Use the local account command to create an authority account.")
    else:
        admin(request)
    try:
        store.create_user(credentials.name.strip(), role, credentials.password, first_admin=role=="admin")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "That account already exists.") from exc
    return {"ok": True}


@router.post("/auth/{role}/login")
def login(role: Role, credentials: Credentials, request: Request, response: Response):
    token = (store.demo_login(credentials.name, role) if local_demo_login(request)
             else store.login(credentials.name.strip(), role, credentials.password))
    if not token:
        raise HTTPException(401, "Check your account name and password.")
    cookie = cookie_name(request, role)
    store.logout(request.cookies.get(cookie, ""))
    response.set_cookie(cookie, token, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https", max_age=store.SESSION_SECONDS)
    return {"ok": True}


@router.post("/auth/{role}/logout")
def logout(role: Role, request: Request, response: Response):
    cookie = cookie_name(request, role)
    store.logout(request.cookies.get(cookie, ""))
    response.delete_cookie(cookie)
    return {"ok": True}


def inbox_start(db, user):
    row = db.execute("SELECT through_id FROM inbox_resets WHERE owner=?", (user["owner"],)).fetchone()
    return row[0] if row else 0


class InboxReset(BaseModel):
    action: Literal["reset", "restore"]
    through: int = Field(ge=0, le=2**63 - 1)


@router.post("/authority/reset")
def reset_inbox(change: InboxReset, user=Depends(admin)):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if change.action == "restore":
            db.execute("DELETE FROM inbox_resets WHERE owner=?", (user["owner"],))
        else:
            # Keep activity that arrived while the confirmation dialog was open.
            latest = db.execute("SELECT coalesce(max(id),0) FROM turns").fetchone()[0]
            if change.through > latest or change.through < inbox_start(db, user):
                raise HTTPException(409, "Dashboard changed. Refresh and try again.")
            db.execute("INSERT OR REPLACE INTO inbox_resets(owner,through_id) VALUES (?,?)",
                       (user["owner"], change.through))
    return {"ok": True}


@router.get("/authority/feed")
def feed(request: Request, view: Literal["all", "unread", "blocked", "suspected"] = "all",
         search: str = "", status: Literal["", "open", "acknowledged", "resolved"] = "",
         start: int = 0, end: int = 0, before: int = 0, since: int = -1, user=Depends(admin)):
    where = ["turns.id>:through"]
    args = {"reviewer": user["name"], "start": start, "end": end, "before": before,
            "search": search.strip(), "status": status, "view": view, "since": since}
    if search.strip():
        where.append("instr(lower(employee),lower(:search))>0")
    if start and end:
        where.append("created>=:start AND created<:end")
    if status:
        where.append("status=:status")
    source = """ FROM turns LEFT JOIN seen ON seen.turn=turns.id AND reviewer=:reviewer
                 WHERE """ + " AND ".join(where)
    with store.connect() as db:
        db.execute("BEGIN")
        args["through"] = inbox_start(db, user)
        counts = db.execute("""SELECT count(*) AS total, count(*) FILTER(WHERE seen.turn IS NULL) AS unread,
                               count(*) FILTER(WHERE severity='blocked') AS blocked,
                               count(*) FILTER(WHERE severity='suspected') AS suspected""" + source, args).fetchone()
        if view == "unread":
            source += " AND seen.turn IS NULL"
        elif view != "all":
            source += " AND severity=:view"
        if before:
            source += " AND id<:before"
        rows = db.execute("""SELECT id, employee, created, substr(query,1,140) AS preview, severity,
                             status, failed, seen.turn IS NULL AS unread""" + source +
                          " ORDER BY id DESC LIMIT 41", args).fetchall()
        latest = db.execute("SELECT coalesce(max(id),0) FROM turns").fetchone()[0]
        changes = []
        if since >= 0:
            changes = [dict(row) for row in db.execute(
                """SELECT severity,count(*) AS n,max(id) AS latest FROM turns
                   WHERE id>max(:since,:through) GROUP BY severity""", args)]
        revision = db.execute("SELECT coalesce(max(id),0) FROM reviews").fetchone()[0]
    return dict(name=user["name"], counts=dict(counts), items=[dict(r) for r in rows[:40]],
                more=len(rows)>40, latest=latest, changes=changes, revision=revision,
                through=args["through"], offline=request.app.state.offline)


def get_turn(db, turn, through):
    row = db.execute("SELECT * FROM turns WHERE id=? AND id>?", (turn, through)).fetchone()
    if not row:
        raise HTTPException(404, "Message unavailable.")
    return row


@router.get("/authority/turn/{turn}")
def detail(turn: int, user=Depends(admin)):
    with store.connect() as db:
        db.execute("BEGIN")
        through = inbox_start(db, user)
        item = dict(get_turn(db, turn, through))
        for key in ("replies", "evidence"):
            item[key] = json.loads(item[key])
        item["seen"] = bool(db.execute("SELECT 1 FROM seen WHERE reviewer=? AND turn=?",
                                       (user["name"], turn)).fetchone())
        item["reviews"] = [dict(row) for row in db.execute(
            "SELECT * FROM reviews WHERE turn=? ORDER BY id", (turn,))]
        for direction, op, order in (("previous", "<", "DESC"), ("next", ">", "ASC")):
            adjacent = db.execute(f"""SELECT id FROM turns WHERE thread=? AND id>? AND id{op}?
                                      ORDER BY id {order} LIMIT 1""", (item["thread"], through, turn)).fetchone()
            item[direction] = adjacent[0] if adjacent else None
        del item["thread"]
    return item


class Review(BaseModel):
    status: Literal["read", "acknowledged", "resolved", "open", "note"]
    note: str = Field(default="", max_length=2000)


@router.post("/authority/turn/{turn}")
def update(turn: int, review: Review, user=Depends(admin)):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        item = get_turn(db, turn, inbox_start(db, user))
        db.execute("INSERT OR IGNORE INTO seen VALUES (?,?)", (user["name"], turn))
        if review.status != "read":
            note = review.note.strip()
            if review.status == "note" and not note:
                raise HTTPException(400, "Enter a note first.")
            if review.status != "note":
                if item["severity"] == "normal":
                    raise HTTPException(400, "Only flags can change review status.")
                db.execute("UPDATE turns SET status=? WHERE id=?", (review.status, turn))
            db.execute("INSERT INTO reviews(turn,reviewer,created,status,note) VALUES(?,?,?,?,?)",
                       (turn, user["name"], int(time.time()), review.status, note))
    return {"ok": True}
