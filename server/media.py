import json
import math
import os
import re
import secrets
import shutil
import stat
import time
from pathlib import Path

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse

from .auth import DB
from .db import DATA, MEDIA, ORIGIN, now, one, scalar, tx
from .security import (
    AVATAR_PATH,
    MAX_AVATAR,
    MAX_UPLOAD,
    UPLOAD_PATH,
    clean,
    fail,
    publisher,
    user,
)

api = APIRouter()
JOBS = Path(os.environ.get("UNITOK_JOBS", DATA / "queue")).resolve()
FREE = int(os.environ.get("UNITOK_FREE_MB", "512")) * 1024**2
BUDGET = int(os.environ.get("UNITOK_BUDGET_MB", "10240")) * 1024**2


def checked(path, limit):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 1 <= info.st_size <= limit:
        fail(422, "Не удалось обработать файл")
    return os.fdopen(os.open(path, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK), "rb")


def transfer(src, dst, max_size):
    with checked(src, max_size) as f, dst.open("xb") as out:
        count = 0
        while chunk := f.read(262144):
            count += len(chunk)
            if count > max_size:
                fail(413, "Превышен размер файла")
            out.write(chunk)


def process(file, avatar=False):
    JOBS.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not (JOBS / "health").exists():
        fail(503, "Обработчик ещё запускается")
    if (
        min(shutil.disk_usage(p).free for p in (DATA, JOBS)) < FREE
        or sum(p.stat().st_size for p in MEDIA.iterdir()) >= BUDGET
    ):
        fail(507, "Хранилище заполнено")
    tag = secrets.token_hex(16)
    d = JOBS / tag
    d.mkdir(0o700)
    try:
        # Docker runs the isolated worker with the same unprivileged numeric UID.
        with (d / "input").open("xb") as out:
            count = 0
            while chunk := file.read(512 * 1024):
                count += len(chunk)
                if count > (MAX_AVATAR if avatar else MAX_UPLOAD):
                    fail(413, "Максимум 80 МБ")
                out.write(chunk)
        if avatar:
            (d / "avatar").touch()
        (d / "ready").touch()
        until = time.monotonic() + 248
        while not (d / "done").exists():
            if time.monotonic() > until:
                fail(503, "Обработка заняла слишком много времени")
            time.sleep(0.15)
        with checked(d / "done", 1024) as f:
            meta = json.load(f)
        kind = meta.get("kind")
        if avatar:
            if kind != "avatar":
                fail(422, "Не удалось прочитать фото. Выберите другое изображение.")
            picture = tag + ".jpg"
            try:
                transfer(d / "avatar.jpg", MEDIA / picture, MAX_AVATAR)
            except BaseException:
                (MEDIA / picture).unlink(missing_ok=True)
                raise
            return picture
        if kind not in ("video", "photo"):
            fail(
                422,
                "Проверьте файл. Фото до 40 Мп или видео до 2 минут в MP4, MOV, WebM.",
            )
        duration = float(meta["duration"])
        if not math.isfinite(duration) or not 0 <= duration <= 120.2:
            fail(422, "Проверьте длительность")
        ext = ".mp4" if kind == "video" else ".jpg"
        media = tag + ext
        cover = tag + ".cover.jpg"
        try:
            transfer(d / ("main" + ext), MEDIA / media, MAX_UPLOAD)
            transfer(d / "poster.jpg", MEDIA / cover, 3000000)
        except BaseException:
            for n in (media, cover):
                (MEDIA / n).unlink(missing_ok=True)
            raise
        return kind, media, cover, duration
    finally:
        shutil.rmtree(d, ignore_errors=True)


def receipt(pid, status):
    return {
        "id": pid,
        "status": status,
        "url": ORIGIN + "/p/" + str(pid) if status == "public" else None,
    }


@api.post(UPLOAD_PATH, status_code=201, summary="Upload a short video or a photo")
def upload(req: Request, file: UploadFile = File(...), caption: str = Form(""), db=DB):
    u, agent = publisher(db, req)
    caption = clean(caption, 400)
    if file.size and file.size > MAX_UPLOAD:
        fail(413, "Максимум 80 МБ")
    if scalar(db, "SELECT count(*) FROM posts WHERE uid=? AND status='pending'", u["id"]) >= 12:
        fail(409, "Подождите проверки предыдущих публикаций")
    kind, media, cover, duration = process(file.file)
    try:
        with tx(db):
            # The key, session or user could have been revoked during conversion.
            current, is_agent = publisher(db, req)
            if current["id"] != u["id"] or agent != is_agent:
                fail(403, "Нужна авторизация")
            status = "public" if current["owner"] and not agent else "pending"
            pid = db.execute(
                """INSERT INTO posts(uid,kind,caption,file,cover,duration,status,agent,created,published)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    u["id"],
                    kind,
                    caption,
                    media,
                    cover,
                    duration,
                    status,
                    int(agent),
                    now(),
                    now() if status == "public" else None,
                ),
            ).lastrowid
    except BaseException:
        for n in (media, cover):
            (MEDIA / n).unlink(missing_ok=True)
        raise
    return receipt(pid, status)


@api.get("/api/v1/posts/{pid}", summary="Status of an upload owned by the account")
def upload_status(pid: int, req: Request, db=DB):
    u, agent = publisher(db, req)
    p = one(db, "SELECT * FROM posts WHERE uid=? AND id=?", u["id"], pid)
    if not p or (agent and not p["agent"]):
        fail(404, "Публикация не найдена")
    return receipt(pid, p["status"])


def blocked(db, a, b):
    return bool(
        a
        and scalar(
            db,
            "SELECT 1 FROM links WHERE kind='block' AND ((uid=? AND target=?) OR (uid=? AND target=?))",
            a,
            b,
            b,
            a,
        )
    )


def accessible(db, pid, u, public=False):
    p = one(
        db,
        "SELECT p.*,u.disabled FROM posts p JOIN users u ON u.id=p.uid WHERE p.id=?",
        pid,
    )
    if not p:
        fail(404, "Публикация не найдена")
    admin = bool(u and u["owner"])
    own = bool(u and u["id"] == p["uid"])
    if (p["status"] != "public" or p["disabled"]) and (public or not (own or admin)):
        fail(404, "Публикация недоступна")
    if u and not admin and blocked(db, u["id"], p["uid"]):
        fail(404, "Публикация недоступна")
    return p


@api.get("/media/{pid}/{what}")
def media(pid: int, what: str, req: Request, db=DB):
    if what not in ("play", "cover", "download"):
        fail(404, "Файл не найден")
    p = accessible(db, pid, user(db, req, False))
    path = MEDIA / (p["cover"] if what == "cover" else p["file"])
    if not path.is_file():
        fail(404, "Файл не найден")
    args = {"filename": f"unitok-{pid}{path.suffix}"} if what == "download" else {}
    return FileResponse(
        path, media_type="video/mp4" if path.suffix == ".mp4" else "image/jpeg", **args
    )


@api.post(AVATAR_PATH)
def upload_avatar(req: Request, file: UploadFile = File(...), db=DB):
    uid = user(db, req)["id"]
    if file.size and file.size > MAX_AVATAR:
        fail(413, "Фото слишком большое")
    picture = process(file.file, avatar=True)
    obsolete = []
    try:
        with tx(db):
            u = user(db, req)
            if u["id"] != uid:
                fail(403, "Войдите заново")
            obsolete.append(scalar(db, "SELECT picture FROM avatars WHERE uid=?", uid))
            db.execute("DELETE FROM avatars WHERE uid=?", (uid,))
            if u["owner"]:
                obsolete.append(u["picture"])
                db.execute("UPDATE users SET picture=? WHERE id=?", (picture, uid))
            else:
                db.execute(
                    "INSERT INTO avatars(uid,picture,created) VALUES(?,?,?)",
                    (uid, picture, now()),
                )
    except BaseException:
        (MEDIA / picture).unlink(missing_ok=True)
        raise
    for old in filter(None, obsolete):
        (MEDIA / old).unlink(missing_ok=True)
    return {"status": "public" if u["owner"] else "pending"}


@api.post(AVATAR_PATH + "/remove")
def remove_avatar(req: Request, db=DB):
    with tx(db):
        u = user(db, req)
        uid = u["id"]
        pending = scalar(db, "SELECT picture FROM avatars WHERE uid=?", uid)
        db.execute("DELETE FROM avatars WHERE uid=?", (uid,))
        db.execute("UPDATE users SET picture=NULL WHERE id=?", (uid,))
    for old in filter(None, [pending, u["picture"]]):
        (MEDIA / old).unlink(missing_ok=True)
    return {"ok": True}


@api.get(AVATAR_PATH + "/{picture}")
def avatar_image(picture: str, req: Request, db=DB):
    if not re.fullmatch(r"[a-f0-9]{32}\.jpg", picture):
        fail(404, "Фото не найдено")
    u = user(db, req, False)
    admin = u and u["owner"]
    uid = u["id"] if u else 0
    author = scalar(db, "SELECT id FROM users WHERE picture=? AND disabled=0", picture)
    if not author and u:
        author = scalar(
            db,
            """SELECT a.uid FROM avatars a JOIN users u ON a.uid=u.id
            WHERE a.picture=? AND u.disabled=0 AND (a.uid=? OR ?)""",
            picture,
            uid,
            int(bool(admin)),
        )
    if not author or (not admin and blocked(db, uid, author)) or not (MEDIA / picture).is_file():
        fail(404, "Фото недоступно")
    return FileResponse(MEDIA / picture, media_type="image/jpeg")
