from fastapi import APIRouter, Query, Request

from .auth import DB
from .db import MEDIA, note, now, one, rows, scalar, tx
from .media import accessible, blocked
from .security import clean, fail, ip, throttle, user

api = APIRouter(prefix="/api")


def who(db, req, required=False):
    u = user(db, req, required)
    return u, u["id"] if u else 0


def visible(alias="u"):
    return f""" {alias}.disabled=0 AND NOT EXISTS(SELECT 1 FROM links b WHERE b.kind='block'
        AND ((b.uid=:me AND b.target={alias}.id) OR (b.target=:me AND b.uid={alias}.id))) """


FIELDS = """SELECT p.id,p.uid,p.kind,p.caption,p.duration,p.status,p.created,p.audio,p.views,p.agent,
    u.username,u.avatar,u.picture,u.name,u.owner,
    (SELECT count(*) FROM reactions r WHERE r.pid=p.id AND r.kind='like') likes,
    (SELECT count(*) FROM reactions r WHERE r.pid=p.id AND r.kind='save') saves,
    (SELECT count(*) FROM comments c JOIN users cu ON cu.id=c.uid WHERE c.pid=p.id AND c.status='public' AND cu.disabled=0) comments,
    EXISTS(SELECT 1 FROM reactions WHERE uid=:me AND pid=p.id AND kind='like') liked,
    EXISTS(SELECT 1 FROM reactions WHERE uid=:me AND pid=p.id AND kind='save') saved,
    EXISTS(SELECT 1 FROM links WHERE uid=:me AND target=p.uid AND kind='follow') following
    FROM posts p JOIN users u ON u.id=p.uid WHERE """


@api.get("/feed")
def feed(
    req: Request,
    mode: str = "all",
    author: int = Query(0, ge=0, lt=2**63),
    q: str = "",
    before: int = Query(0, ge=0, lt=2**63),
    pid: int = Query(0, ge=0, lt=2**63),
    db=DB,
):
    u, uid = who(db, req)
    if mode not in ("all", "following", "saved", "liked"):
        fail(400, "Неизвестный раздел")
    if mode != "all" and not u:
        fail(401, "Войдите в аккаунт")
    params = {
        "me": uid,
        "q": clean(q, 60).casefold(),
        "author": author,
        "before": before,
        "pid": pid,
    }
    if pid:
        accessible(db, pid, u)
        where = "p.id=:pid"
    else:
        where = visible() + " AND (p.status='public' OR (p.uid=:me AND :author=:me))"
        if author:
            where += " AND p.uid=:author"
        if before:
            where += " AND p.id<:before"
        if mode == "following":
            where += " AND EXISTS(SELECT 1 FROM links l WHERE l.uid=:me AND l.target=u.id AND l.kind='follow')"
        if mode in ("saved", "liked"):
            params["kind"] = "save" if mode == "saved" else "like"
            where += " AND EXISTS(SELECT 1 FROM reactions r WHERE r.pid=p.id AND r.uid=:me AND r.kind=:kind)"
        if q:
            where += " AND instr(fold(p.caption || ' @' || u.username || ' ' || u.name),:q)>0"
    db.create_function("fold", 1, str.casefold)
    items = [dict(r) for r in db.execute(FIELDS + where + " ORDER BY p.id DESC LIMIT 25", params)]
    return {"items": items[:24], "next": items[23]["id"] if len(items) > 24 else 0}


@api.get("/people")
def people(req: Request, q: str = "", db=DB):
    u, uid = who(db, req)
    db.create_function("fold", 1, str.casefold)
    query = (
        "SELECT u.id,u.username,u.name,u.avatar,u.picture,u.owner FROM users u WHERE "
        + visible()
        + " AND instr(fold('@'||u.username||' '||u.name),:q)>0 ORDER BY u.id DESC LIMIT 24"
    )
    return [dict(r) for r in db.execute(query, {"me": uid, "q": clean(q, 60).casefold()})]


@api.get("/profile/{uid}")
def profile(req: Request, uid: int, db=DB):
    u, self = who(db, req)
    p = one(
        db,
        "SELECT id,username,name,avatar,picture,bio,owner FROM users WHERE id=? AND disabled=0",
        uid,
    )
    if not p or blocked(db, self, uid):
        fail(404, "Профиль недоступен")
    return {
        **dict(p),
        "followers": scalar(db, "SELECT count(*) FROM links WHERE target=? AND kind='follow'", uid),
        "subscriptions": scalar(
            db, "SELECT count(*) FROM links WHERE uid=? AND kind='follow'", uid
        ),
        "likes": scalar(
            db,
            "SELECT count(*) FROM reactions r JOIN posts p ON p.id=r.pid WHERE p.uid=? AND p.status='public' AND r.kind='like'",
            uid,
        ),
        "following": bool(
            scalar(
                db,
                "SELECT 1 FROM links WHERE uid=? AND target=? AND kind='follow'",
                self,
                uid,
            )
        ),
    }


@api.post("/profile")
def edit(req: Request, data: dict, db=DB):
    u = user(db, req)
    throttle(db, "profile:" + str(u["id"]), 10, 3600)
    name = clean(data.get("name"), 30, 1)
    bio = clean(data.get("bio"), 140)
    avatar = data.get("avatar")
    if type(avatar) != int or not 0 <= avatar <= 5:
        fail(400, "Выберите аватар")
    if u["owner"]:
        db.execute(
            "UPDATE users SET name=?,bio=?,avatar=? WHERE id=?",
            (name, bio, avatar, u["id"]),
        )
    else:
        db.execute("UPDATE users SET avatar=? WHERE id=?", (avatar, u["id"]))
        if name != u["name"] or bio != u["bio"]:
            db.execute(
                "INSERT OR REPLACE INTO profiles(uid,name,bio,created) VALUES(?,?,?,?)",
                (u["id"], name, bio, now()),
            )
            return {"status": "pending"}
    return {"status": "public"}


@api.post("/links/{target}/{kind}")
def link(req: Request, target: int, kind: str, data: dict, db=DB):
    u, uid = who(db, req, True)
    if uid == target or kind not in ("follow", "block") or type(data.get("on")) != bool:
        fail(400, "Недоступно")
    throttle(db, "links:" + str(uid), 80, 600)
    with tx(db):
        if not one(db, "SELECT id FROM users WHERE id=? AND disabled=0", target):
            fail(404, "Нет пользователя")
        if data["on"]:
            if kind == "block":
                db.execute(
                    "DELETE FROM links WHERE kind='follow' AND ((uid=? AND target=?) OR (uid=? AND target=?))",
                    (uid, target, target, uid),
                )
                db.execute(
                    "DELETE FROM notices WHERE (uid=? AND actor=?) OR (uid=? AND actor=?)",
                    (uid, target, target, uid),
                )
            elif blocked(db, uid, target):
                fail(403, "Подписка недоступна")
            if (
                db.execute(
                    "INSERT OR IGNORE INTO links VALUES(?,?,?,?)",
                    (uid, target, kind, now()),
                ).rowcount
                and kind == "follow"
            ):
                note(db, target, uid, "follow")
        else:
            db.execute(
                "DELETE FROM links WHERE uid=? AND target=? AND kind=?",
                (uid, target, kind),
            )
    return {"ok": True}


@api.get("/blocks")
def blocks(req: Request, db=DB):
    u = user(db, req)
    return rows(
        db,
        "SELECT u.id,u.username,u.avatar,u.picture FROM links l JOIN users u ON l.target=u.id WHERE l.kind='block' AND l.uid=?",
        u["id"],
    )


@api.post("/posts/{pid}/view")
def view(req: Request, pid: int, db=DB):
    u, uid = who(db, req)
    accessible(db, pid, u, True)
    # No persistent viewer list. Unique views are estimated over a six-hour window.
    throttle(db, "view-ip:" + ip(req), 480, 600)
    throttle(db, "view:" + str(uid or ip(req)) + ":" + str(pid), 1, 21600)
    db.execute("UPDATE posts SET views=views+1 WHERE id=?", (pid,))
    return {"ok": True}


@api.post("/posts/{pid}/react")
def react(req: Request, pid: int, data: dict, db=DB):
    u, uid = who(db, req, True)
    kind = data.get("kind")
    if kind not in ("like", "save") or type(data.get("on")) != bool:
        fail(400, "Неизвестное действие")
    throttle(db, "react:" + str(uid), 150, 600)
    with tx(db):
        p = accessible(db, pid, u, True)
        if data["on"]:
            if (
                db.execute(
                    "INSERT OR IGNORE INTO reactions VALUES(?,?,?,?)",
                    (uid, pid, kind, now()),
                ).rowcount
                and kind == "like"
            ):
                note(db, p["uid"], uid, "like", pid)
        else:
            db.execute(
                "DELETE FROM reactions WHERE uid=? AND pid=? AND kind=?",
                (uid, pid, kind),
            )
        return {
            "on": data["on"],
            "count": scalar(db, "SELECT count(*) FROM reactions WHERE pid=? AND kind=?", pid, kind),
        }


@api.get("/posts/{pid}/comments")
def comments(req: Request, pid: int, before: int = Query(0, ge=0, lt=2**63), db=DB):
    u, uid = who(db, req)
    accessible(db, pid, u, True)
    sql = (
        """SELECT c.id,c.body,c.uid,c.created,c.status,u.username,u.name,u.avatar,u.picture,u.owner
        FROM comments c JOIN users u ON u.id=c.uid WHERE c.pid=:pid AND (c.status='public' OR (c.uid=:me AND c.status='pending'))
        AND (:before=0 OR c.id<:before) AND """
        + visible()
        + " ORDER BY c.id DESC LIMIT 41"
    )
    result = [dict(r) for r in db.execute(sql, {"pid": pid, "me": uid, "before": before})]
    return {"items": result[:40], "next": result[39]["id"] if len(result) > 40 else 0}


@api.post("/posts/{pid}/comments")
def comment(req: Request, pid: int, data: dict, db=DB):
    u, uid = who(db, req, True)
    text = clean(data.get("body"), 300, 1)
    throttle(db, "comment:" + str(uid), 16, 600)
    with tx(db):
        p = accessible(db, pid, u, True)
        status = "public" if u["owner"] else "pending"
        cid = db.execute(
            "INSERT INTO comments(uid,pid,body,status,created) VALUES(?,?,?,?,?)",
            (uid, pid, text, status, now()),
        ).lastrowid
        if status == "public":
            note(db, p["uid"], uid, "comment", pid)
    return {"status": status, "id": cid}


@api.get("/notices")
def notices(req: Request, db=DB):
    u = user(db, req)
    with tx(db):
        result = rows(
            db,
            """SELECT n.*,u.avatar,u.picture,u.username,u.name FROM notices n JOIN users u ON u.id=n.actor
            WHERE n.uid=? AND u.disabled=0 ORDER BY n.id DESC LIMIT 60""",
            u["id"],
        )
        db.execute("UPDATE notices SET seen=1 WHERE uid=?", (u["id"],))
    return result


def remove(db, subject, target):
    files = []
    if subject == "post":
        p = one(db, "SELECT * FROM posts WHERE id=?", target)
        files = list({p["file"], p["cover"]})
        db.execute(
            "DELETE FROM reports WHERE subject='comment' AND target IN (SELECT id FROM comments WHERE pid=?)",
            (target,),
        )
        db.execute("DELETE FROM posts WHERE id=?", (target,))
    elif subject == "comment":
        db.execute("DELETE FROM comments WHERE id=?", (target,))
    db.execute("DELETE FROM reports WHERE subject=? AND target=?", (subject, target))
    return files


@api.post("/remove/{subject}/{target}")
def delete(req: Request, subject: str, target: int, db=DB):
    u = user(db, req)
    with tx(db):
        if subject not in ("post", "comment"):
            fail(400, "Неизвестный тип")
        row = one(db, f"SELECT uid FROM {subject}s WHERE id=?", target)
        if not row or (u["id"] != row["uid"] and not u["owner"]):
            fail(403, "Нет доступа")
        files = remove(db, subject, target)
    for f in files:
        (MEDIA / f).unlink(missing_ok=True)
    return {"ok": True}


@api.post("/report/{subject}/{target}")
def report(req: Request, subject: str, target: int, data: dict, db=DB):
    u = user(db, req)
    reason = clean(data.get("reason"), 160, 2)
    throttle(db, "reports:" + str(u["id"]), 12, 3600)
    if subject == "post":
        accessible(db, target, u, True)
    elif subject == "comment":
        c = one(db, "SELECT pid,uid FROM comments WHERE id=? AND status='public'", target)
        if not c or blocked(db, u["id"], c["uid"]):
            fail(404, "Не найдено")
        accessible(db, c["pid"], u, True)
    elif subject == "user":
        if not one(db, "SELECT 1 FROM users WHERE id=? AND disabled=0", target):
            fail(404, "Не найдено")
    else:
        fail(400, "Неизвестный тип")
    db.execute(
        "INSERT OR IGNORE INTO reports(uid,subject,target,reason,created) VALUES(?,?,?,?,?)",
        (u["id"], subject, target, reason, now()),
    )
    return {"ok": True}


@api.get("/moderation")
def moderation(req: Request, db=DB):
    user(db, req, True, True)
    return {
        "posts": rows(
            db,
            """SELECT p.id,p.kind,p.uid,p.caption,p.agent,u.username FROM posts p JOIN users u ON u.id=p.uid
            WHERE p.status='pending' AND u.disabled=0 ORDER BY p.id LIMIT 30""",
        ),
        "comments": rows(
            db,
            """SELECT c.id,c.pid,c.uid,c.body,u.username FROM comments c JOIN users u ON u.id=c.uid
            WHERE c.status='pending' AND u.disabled=0 ORDER BY c.id LIMIT 60""",
        ),
        "avatars": rows(
            db,
            """SELECT a.id,a.uid,a.picture,u.username FROM avatars a JOIN users u ON u.id=a.uid
            WHERE u.disabled=0 ORDER BY a.id LIMIT 40""",
        ),
        "profiles": rows(
            db,
            """SELECT p.uid AS id,p.uid,p.name,p.bio,u.username FROM profiles p JOIN users u ON u.id=p.uid
            WHERE u.disabled=0 ORDER BY p.created LIMIT 40""",
        ),
        "reports": rows(
            db,
            """SELECT r.*,COALESCE(p.uid,c.uid,usr.id) AS author,COALESCE(p.id,c.pid) AS pid,
            COALESCE(c.body,p.caption,usr.name || ' · ' || usr.bio) body,
            (SELECT username FROM users WHERE id=COALESCE(p.uid,c.uid,usr.id)) username
            FROM reports r LEFT JOIN posts p ON r.subject='post' AND r.target=p.id
            LEFT JOIN comments c ON r.subject='comment' AND r.target=c.id
            LEFT JOIN users usr ON r.subject='user' AND r.target=usr.id ORDER BY r.id LIMIT 60""",
        ),
        "banned": rows(db, "SELECT id,username FROM users WHERE disabled=1"),
    }


@api.post("/moderation/{subject}/{target}/{action}")
def review(req: Request, subject: str, target: int, action: str, db=DB):
    files = []
    with tx(db):
        admin = user(db, req, True, True)
        if subject == "avatar" and action in ("approve", "reject"):
            # Immutable queue IDs bind the decision to the exact photo that was reviewed.
            row = one(db, "SELECT * FROM avatars WHERE id=?", target)
            if not row:
                fail(404, "Фото уже проверено или заменено")
            uid = row["uid"]
            if action == "approve":
                old = scalar(db, "SELECT picture FROM users WHERE id=?", uid)
                db.execute("UPDATE users SET picture=? WHERE id=?", (row["picture"], uid))
                if old:
                    files.append(old)
            else:
                files.append(row["picture"])
            db.execute("DELETE FROM avatars WHERE id=?", (target,))
            note(
                db,
                uid,
                admin["id"],
                "avatar_ok" if action == "approve" else "avatar_no",
            )
        elif subject in ("post", "comment", "profile") and action in (
            "approve",
            "reject",
        ):
            ok = action == "approve"
            table = subject + "s"
            row = (
                one(db, "SELECT * FROM profiles WHERE uid=?", target)
                if subject == "profile"
                else one(db, f"SELECT * FROM {table} WHERE id=? AND status='pending'", target)
            )
            if not row:
                fail(404, "Уже проверено")
            if subject == "profile":
                if ok:
                    db.execute(
                        "UPDATE users SET name=?,bio=? WHERE id=?",
                        (row["name"], row["bio"], target),
                    )
                db.execute("DELETE FROM profiles WHERE uid=?", (target,))
            elif not ok:
                files = remove(db, subject, target)
            elif subject == "post":
                db.execute(
                    "UPDATE posts SET status='public',published=? WHERE id=?",
                    (now(), target),
                )
            else:
                db.execute("UPDATE comments SET status='public' WHERE id=?", (target,))
                p = one(db, "SELECT uid FROM posts WHERE id=?", row["pid"])
                if p and not blocked(db, p["uid"], row["uid"]):
                    note(db, p["uid"], row["uid"], "comment", row["pid"])
            note(
                db,
                row["uid"],
                admin["id"],
                subject + ("_ok" if ok else "_no"),
                (target if subject == "post" else row["pid"])
                if ok and subject != "profile"
                else None,
            )
        elif subject == "report" and action == "dismiss":
            db.execute("DELETE FROM reports WHERE id=?", (target,))
        elif subject == "user" and action in ("ban", "unban"):
            if not db.execute(
                "UPDATE users SET disabled=? WHERE id=? AND owner=0 AND username!='unitok'",
                (int(action == "ban"), target),
            ).rowcount:
                fail(403, "Действие недоступно")
            for table in ("sessions", "api_keys", "challenges"):
                db.execute(f"DELETE FROM {table} WHERE uid=?", (target,))
            db.execute("DELETE FROM reports WHERE subject='user' AND target=?", (target,))
        else:
            fail(400, "Неизвестное действие")
    for f in files:
        (MEDIA / f).unlink(missing_ok=True)
    return {"ok": True}
