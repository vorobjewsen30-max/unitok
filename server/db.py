"""SQLite storage. One connection per request, WAL and explicit write transactions."""

import hashlib
import os
import secrets
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("UNITOK_DATA", ROOT / "data")).resolve()
MEDIA = DATA / "media"
OWNER = "arseniimc11"
ORIGIN = os.getenv("UNITOK_ORIGIN", "http://127.0.0.1:8080").rstrip("/")
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(
 id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, password TEXT NOT NULL,
 name TEXT NOT NULL, bio TEXT DEFAULT '', avatar INTEGER DEFAULT 0, owner INTEGER DEFAULT 0,
 phone TEXT, recovery TEXT, disabled INTEGER DEFAULT 0, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS avatars(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER UNIQUE NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 picture TEXT UNIQUE NOT NULL, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS profiles(uid INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,name TEXT,bio TEXT,created INTEGER);
CREATE TABLE IF NOT EXISTS sessions(
 hash TEXT PRIMARY KEY, uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS ses_usr ON sessions(uid);
CREATE TABLE IF NOT EXISTS challenges(
 hash TEXT PRIMARY KEY, uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 phone TEXT NOT NULL, purpose TEXT NOT NULL, sid TEXT NOT NULL, expires INTEGER NOT NULL, tries INTEGER DEFAULT 0,
 UNIQUE(uid,purpose));
CREATE TABLE IF NOT EXISTS api_keys(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 hash TEXT UNIQUE NOT NULL, label TEXT NOT NULL, tail TEXT NOT NULL, created INTEGER NOT NULL, used INTEGER);
CREATE TABLE IF NOT EXISTS posts(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 kind TEXT NOT NULL, caption TEXT NOT NULL, file TEXT UNIQUE NOT NULL, cover TEXT NOT NULL,
 duration REAL NOT NULL, status TEXT NOT NULL, agent INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL,
 published INTEGER, audio TEXT DEFAULT '', views INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS post_time ON posts(status,published DESC,id DESC);
CREATE INDEX IF NOT EXISTS post_author ON posts(uid,id DESC);
CREATE TABLE IF NOT EXISTS comments(
 id INTEGER PRIMARY KEY AUTOINCREMENT, pid INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
 uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, body TEXT NOT NULL, status TEXT NOT NULL, created INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS com_post ON comments(pid,status,id DESC);
CREATE TABLE IF NOT EXISTS reactions(
 uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 pid INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE, kind TEXT NOT NULL, created INTEGER NOT NULL,
 PRIMARY KEY(uid,pid,kind));
CREATE INDEX IF NOT EXISTS react_post ON reactions(pid,kind);
CREATE TABLE IF NOT EXISTS links(
 uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 target INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, kind TEXT NOT NULL, created INTEGER NOT NULL,
 PRIMARY KEY(uid,target,kind));
CREATE INDEX IF NOT EXISTS link_target ON links(target,kind);
CREATE TABLE IF NOT EXISTS reports(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL REFERENCES users(id),
 subject TEXT NOT NULL, target INTEGER NOT NULL, reason TEXT NOT NULL, created INTEGER NOT NULL, UNIQUE(uid,subject,target));
CREATE TABLE IF NOT EXISTS notices(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL REFERENCES users(id),
 actor INTEGER NOT NULL REFERENCES users(id), action TEXT NOT NULL, pid INTEGER REFERENCES posts(id) ON DELETE CASCADE,
 seen INTEGER DEFAULT 0, created INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS notices_user ON notices(uid,id DESC);
CREATE TABLE IF NOT EXISTS limits(k TEXT PRIMARY KEY, total INTEGER NOT NULL, expiry INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS limits_time ON limits(expiry);
"""


def now():
    return int(time.time())


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def connect():
    db = sqlite3.connect(
        DATA / "unitok.sqlite",
        timeout=10,
        isolation_level=None,
        check_same_thread=False,
    )
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=10000")
    return db


@contextmanager
def tx(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def one(db, sql, *args):
    return db.execute(sql, args).fetchone()


def scalar(db, sql, *args):
    row = one(db, sql, *args)
    return row[0] if row else None


def rows(db, sql, *args):
    return [dict(r) for r in db.execute(sql, args)]


def init():
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    MEDIA.mkdir(mode=0o700, exist_ok=True)
    db = connect()
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    with tx(db):
        if not any(r["name"] == "picture" for r in db.execute("PRAGMA table_info(users)")):
            db.execute("ALTER TABLE users ADD COLUMN picture TEXT")
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS user_picture ON users(picture) WHERE picture IS NOT NULL"
        )
        if not scalar(db, "SELECT v FROM meta WHERE k='site'"):
            db.execute("INSERT INTO meta VALUES('site',?)", (secrets.token_hex(16),))
        if not scalar(db, "SELECT v FROM meta WHERE k='seed'"):
            db.execute("INSERT INTO meta VALUES('seed','1')")
            db.execute(
                "INSERT INTO users(username,password,name,avatar,created) VALUES('unitok','!','Unitok',-1,?)",
                (now(),),
            )
            if os.environ.get("UNITOK_SAMPLES", "1") == "1":
                for i, (tag, caption, sound, duration) in enumerate(
                    [
                        (
                            "waves",
                            "Поймать последнюю волну до заката. #океан #сёрфинг",
                            "Low Tide",
                            9.9,
                        ),
                        (
                            "neon",
                            "Два ракурса ночного Токио. #Япония #город",
                            "Night Line",
                            12,
                        ),
                        ("dog", "Когда услышала слово «гулять». #такса #собаки", "", 0),
                        (
                            "dawn",
                            "Рассвет над Каппадокией 🎈 #Турция #путешествия",
                            "First Light",
                            12,
                        ),
                    ]
                ):
                    cover = tag + ".jpg"
                    file = tag + ".mp4" if duration else cover
                    for name in {cover, file}:
                        shutil.copyfile(ROOT / "samples" / name, MEDIA / name)
                    stamp = now() - 60 * (4 - i)
                    db.execute(
                        """INSERT INTO posts(uid,kind,caption,file,cover,duration,status,created,published,audio)
                    VALUES(1,?,?,?,?,?,'public',?,?,?)""",
                        (
                            "video" if duration else "photo",
                            caption,
                            file,
                            cover,
                            duration,
                            stamp,
                            stamp,
                            sound,
                        ),
                    )
        for table in ("sessions", "challenges"):
            db.execute(f"DELETE FROM {table} WHERE expires<=?", (now(),))
    db.close()


def note(db, uid, actor, action, pid=None):
    if uid == actor:
        return
    if scalar(
        db,
        "SELECT 1 FROM notices WHERE uid=? AND actor=? AND action=? AND pid IS ? AND created>?",
        uid,
        actor,
        action,
        pid,
        now() - 1800,
    ):
        return
    db.execute(
        "INSERT INTO notices(uid,actor,action,pid,created) VALUES(?,?,?,?,?)",
        (uid, actor, action, pid, now()),
    )
