import hmac
import os
import re
import secrets
import sqlite3

from fastapi import APIRouter, Depends, Request, Response

from .db import OWNER, connect, digest, now, one, rows, scalar, tx
from .security import (
    COOKIE,
    SECURE,
    SMS_READY,
    challenge,
    clean,
    fail,
    ip,
    matches,
    pw_hash,
    session,
    throttle,
    user,
    verify_sms,
)

api = APIRouter(prefix="/api")


def database():
    db = connect()
    try:
        yield db
    finally:
        db.close()


DB = Depends(database)


def me(u):
    if not u:
        return None
    return {
        **{k: u[k] for k in ("id", "name", "username", "avatar", "picture", "bio", "owner")},
        "sms": bool(u["phone"]),
        "can_claim": (u["username"] == OWNER and not u["owner"]),
    }


@api.get("/me")
def get_me(req: Request, db=DB):
    u = user(db, req, False)
    return {
        "user": me(u),
        "avatar_upload": True,
        "pending_picture": scalar(db, "SELECT picture FROM avatars WHERE uid=?", u["id"])
        if u
        else None,
        "sms_ready": SMS_READY,
        "unread": scalar(db, "SELECT count(*) FROM notices WHERE uid=? AND seen=0", u["id"])
        if u
        else 0,
    }


def name_of(data):
    name = clean(data.get("username"), 25, 3).lower().removeprefix("@")
    if not re.fullmatch(r"[a-z0-9_]{3,24}", name):
        fail(400, "Ник — от 3 до 24 латинских букв, цифр или знаков _")
    return name


@api.post("/register")
def register(req: Request, res: Response, data: dict, db=DB):
    throttle(db, "reg:" + ip(req), 8, 3600)
    name = name_of(data)
    if name in ("unitok", "support", "admin", "moderator", "unitok_support"):
        fail(409, "Ник занят")
    if name == OWNER:
        invitation = os.environ.get("UNITOK_INVITE_HASH", "")
        if not invitation or not hmac.compare_digest(
            digest(clean(data.get("invite", ""), 120)), invitation
        ):
            fail(403, "Ник зарезервирован. Откройте личную ссылку с сервера.")
    key = pw_hash(data.get("password"))
    with tx(db):
        try:
            uid = db.execute(
                "INSERT INTO users(username,password,name,avatar,created) VALUES(?,?,?,?,?)",
                (name, key, name, secrets.randbelow(6), now()),
            ).lastrowid
        except sqlite3.IntegrityError:
            fail(409, "Ник уже занят")
        u = one(db, "SELECT * FROM users WHERE id=?", uid)
        if name == OWNER:
            db.execute("INSERT INTO meta(k,v) VALUES('invited_uid',?)", (str(uid),))
        session(db, res, u)
    return me(u)


@api.post("/owner/claim")
def claim(req: Request, res: Response, data: dict, db=DB):
    u = user(db, req)
    throttle(db, "claim:" + ip(req), 5, 900)
    if u["username"] != OWNER or u["owner"] or not matches(u, data.get("password")):
        fail(403, "Не удалось подтвердить права")
    with tx(db):
        if scalar(db, "SELECT v FROM meta WHERE k='invited_uid'") != str(u["id"]) or scalar(
            db, "SELECT 1 FROM users WHERE owner=1"
        ):
            fail(403, "Приглашение недействительно")
        db.execute("DELETE FROM meta WHERE k='invited_uid'")
        db.execute("UPDATE users SET owner=1 WHERE id=?", (u["id"],))
        db.execute("DELETE FROM sessions WHERE uid=?", (u["id"],))
        db.execute("DELETE FROM api_keys WHERE uid=?", (u["id"],))
        db.execute("DELETE FROM challenges WHERE uid=?", (u["id"],))
        session(db, res, u)
    return me(one(db, "SELECT * FROM users WHERE id=?", u["id"]))


@api.post("/login")
def login(req: Request, res: Response, data: dict, db=DB):
    name = name_of(data)
    throttle(db, "login:" + ip(req), 24, 900)
    throttle(db, "account:" + name, 12, 600)
    u = one(db, "SELECT * FROM users WHERE username=?", name)
    if not matches(u, data.get("password")) or not u or u["disabled"] or u["username"] == "unitok":
        fail(401, "Неверный ник или пароль")
    if u["phone"]:
        if data.get("recovery"):
            code = digest(clean(data["recovery"], 100, 10))
            with tx(db):
                if not db.execute(
                    "UPDATE users SET phone=NULL,recovery=NULL WHERE id=? AND recovery=?",
                    (u["id"], code),
                ).rowcount:
                    fail(403, "Проверьте резервный код")
                revoke_all(db, u)
                session(db, res, u)
            return {"recovered": True}
        return challenge(db, req, u, u["phone"], "login")
    with tx(db):
        fresh = one(
            db,
            "SELECT * FROM users WHERE id=? AND disabled=0 AND phone IS NULL AND password=?",
            u["id"],
            u["password"],
        )
        if not fresh:
            fail(403, "Повторите вход")
        session(db, res, fresh)
    return me(u)


@api.post("/login/check")
def check(req: Request, res: Response, data: dict, db=DB):
    throttle(db, "otp:" + ip(req), 20, 600)
    c = verify_sms(db, data, "login")
    with tx(db):
        u = one(
            db,
            "SELECT * FROM users WHERE id=? AND phone=? AND disabled=0",
            c["uid"],
            c["phone"],
        )
        if not u:
            fail(403, "Повторите вход")
        session(db, res, u)
    return me(u)


@api.post("/logout")
def logout(req: Request, res: Response, db=DB):
    db.execute("DELETE FROM sessions WHERE hash=?", (digest(req.cookies.get(COOKIE, "")),))
    res.delete_cookie(COOKIE, path="/", secure=SECURE, httponly=True, samesite="lax")
    return {"ok": True}


def confirm(db, req, data):
    u = user(db, req)
    throttle(db, "reauth:" + str(u["id"]), 12, 600)
    if not matches(u, data.get("password")):
        fail(403, "Неверный текущий пароль")
    return u


def revoke_all(db, u):
    for table in ("sessions", "challenges", "api_keys"):
        db.execute(f"DELETE FROM {table} WHERE uid=?", (u["id"],))


@api.post("/security/password")
def change_password(req: Request, res: Response, data: dict, db=DB):
    u = confirm(db, req, data)
    value = pw_hash(data.get("new_password"))
    with tx(db):
        if not db.execute(
            "UPDATE users SET password=? WHERE id=? AND password=?",
            (value, u["id"], u["password"]),
        ).rowcount:
            fail(409, "Войдите снова")
        revoke_all(db, u)
        session(db, res, u)
    return {"ok": True}


@api.post("/security/sms")
def sms_start(req: Request, data: dict, db=DB):
    u = confirm(db, req, data)
    return challenge(
        db,
        req,
        u,
        u["phone"] or clean(data.get("phone"), 16, 9),
        "disable" if u["phone"] else "enable",
    )


@api.post("/security/sms/check")
def sms_check(req: Request, res: Response, data: dict, db=DB):
    u = user(db, req)
    c = verify_sms(db, data, "disable" if u["phone"] else "enable", u["id"])
    recovery = secrets.token_urlsafe(24) if not u["phone"] else None
    with tx(db):
        user(db, req)
        db.execute(
            "UPDATE users SET phone=?,recovery=? WHERE id=?",
            (
                c["phone"] if recovery else None,
                digest(recovery) if recovery else None,
                u["id"],
            ),
        )
        revoke_all(db, u)
        session(db, res, u)
    return {"recovery": recovery}


@api.get("/keys")
def keys(req: Request, db=DB):
    u = user(db, req)
    return rows(
        db,
        "SELECT id,label,tail,created,used FROM api_keys WHERE uid=? ORDER BY id DESC",
        u["id"],
    )


@api.post("/keys")
def new_key(req: Request, data: dict, db=DB):
    u = confirm(db, req, data)
    label = clean(data.get("label"), 40, 1)
    token = "ut_" + secrets.token_urlsafe(36)
    with tx(db):
        user(db, req)
        if scalar(db, "SELECT count(*) FROM api_keys WHERE uid=?", u["id"]) >= 8:
            fail(409, "Можно выпустить до 8 ключей")
        db.execute(
            "INSERT INTO api_keys(uid,label,hash,tail,created) VALUES(?,?,?,?,?)",
            (u["id"], label, digest(token), token[-5:], now()),
        )
    return {"key": token}


@api.post("/keys/{kid}/revoke")
def revoke(kid: int, req: Request, db=DB):
    u = user(db, req)
    if not db.execute("DELETE FROM api_keys WHERE uid=? AND id=?", (u["id"], kid)).rowcount:
        fail(404, "Ключ не найден")
    return {"ok": True}
