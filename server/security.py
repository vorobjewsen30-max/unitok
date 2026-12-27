import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import urllib.parse
import urllib.request

from fastapi import HTTPException, Request
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from .db import ORIGIN, connect, digest, now, one, tx

SECURE = ORIGIN.startswith("https://")
HOST = urllib.parse.urlsplit(ORIGIN).netloc.lower()
if not SECURE and HOST.split(":")[0] not in ("127.0.0.1", "localhost"):
    raise RuntimeError("Only local development can use HTTP.")
COOKIE = "__Host-ut" if SECURE else "dev_ut"
MAX_UPLOAD = 80 * 1024 * 1024
UPLOAD_PATH = "/api/v1/posts"
AVATAR_PATH = "/api/avatar"
MAX_AVATAR = 2 * 1024**2
SMS_ACCOUNT = os.getenv("TWILIO_ACCOUNT_SID", "")
SMS_SERVICE = os.getenv("TWILIO_VERIFY_SERVICE_SID", "")
SMS_SECRET = os.getenv("TWILIO_AUTH_TOKEN", "")
SMS_READY = bool(SMS_ACCOUNT and SMS_SERVICE and SMS_SECRET)
SMS_CAP = int(os.getenv("UNITOK_SMS_DAY", "30"))
slots = threading.BoundedSemaphore(2)


def fail(code, msg):
    raise HTTPException(code, msg)


def clean(value, size, minimum=0):
    if not isinstance(value, str):
        fail(400, "Проверьте текст")
    value = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", " ", value).strip()
    if not minimum <= len(value) <= size:
        fail(400, f"Допустимо от {minimum} до {size} символов")
    return value


def pw_hash(password, salt=None):
    if not isinstance(password, str) or not 10 <= len(password) <= 128:
        fail(400, "Пароль должен содержать от 10 до 128 символов")
    if not slots.acquire(timeout=4):
        fail(429, "Попробуйте чуть позже")
    try:
        salt = salt or secrets.token_hex(16)
        raw = hashlib.scrypt(
            password.encode("utf-8", "replace"),
            salt=bytes.fromhex(salt),
            n=2**17,
            r=8,
            p=1,
            maxmem=180 * 1024**2,
        )
        return salt + "." + raw.hex()
    finally:
        slots.release()


def matches(user, password):
    saved = user["password"] if user and "." in user["password"] else ("0" * 32 + "." + "0" * 128)
    return hmac.compare_digest(saved, pw_hash(password, saved.split(".")[0]))


def throttle(db, key, count, seconds):
    key = digest(key)
    t = now()
    with tx(db):
        if secrets.randbelow(32) == 0:
            db.execute("DELETE FROM limits WHERE expiry<=?", (t,))
            db.execute("DELETE FROM sessions WHERE expires<=?", (t,))
            db.execute("DELETE FROM challenges WHERE expires<=?", (t,))
        hit = one(db, "SELECT * FROM limits WHERE k=?", key)
        if not hit or hit["expiry"] <= t:
            db.execute("INSERT OR REPLACE INTO limits VALUES(?,1,?)", (key, t + seconds))
        elif hit["total"] >= count:
            fail(429, "Лимит запросов. Попробуйте позже")
        else:
            db.execute("UPDATE limits SET total=total+1 WHERE k=?", (key,))


def ip(req):
    return req.client.host if req.client else "unknown"


def user(db, req, required=True, admin=False):
    key = req.cookies.get(COOKIE, "")
    u = (
        one(
            db,
            """SELECT u.* FROM users u JOIN sessions s ON u.id=s.uid
        WHERE s.hash=? AND s.expires>? AND u.disabled=0""",
            digest(key),
            now(),
        )
        if key
        else None
    )
    if not u and required:
        fail(401, "Войдите в аккаунт")
    if admin and (not u or not u["owner"]):
        fail(403, "Только для владельца")
    return u


def publisher(db, req):
    auth = req.headers.get("authorization", "")
    if not auth:
        return user(db, req), False
    if not auth.startswith("Bearer ut_"):
        fail(401, "Недействительный ключ")
    hashed = digest(auth[7:])
    u = one(
        db,
        """SELECT u.* FROM api_keys k JOIN users u ON u.id=k.uid
                    WHERE k.hash=? AND u.disabled=0""",
        hashed,
    )
    if not u:
        fail(401, "Ключ не найден или отозван")
    db.execute("UPDATE api_keys SET used=? WHERE hash=?", (now(), hashed))
    return u, True


def session(db, res, u):
    token = secrets.token_urlsafe(36)
    db.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(token), u["id"], now() + 2592000))
    db.execute(
        "DELETE FROM sessions WHERE uid=? AND hash NOT IN (SELECT hash FROM sessions WHERE uid=? ORDER BY rowid DESC LIMIT 10)",
        (u["id"], u["id"]),
    )
    res.set_cookie(
        COOKIE,
        token,
        max_age=2592000,
        secure=SECURE,
        httponly=True,
        samesite="lax",
        path="/",
    )


def twilio(path, params):
    if not SMS_READY:
        fail(503, "SMS пока не подключены")
    url = f"https://verify.twilio.com/v2/Services/{SMS_SERVICE}/{path}"
    auth = base64.b64encode(f"{SMS_ACCOUNT}:{SMS_SECRET}".encode()).decode()
    request = urllib.request.Request(
        url,
        urllib.parse.urlencode(params).encode(),
        headers={"Authorization": "Basic " + auth},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (400, 404, 429):
            fail(400, "Проверьте номер, код или срок его действия")
        fail(503, "Не удалось обратиться к сервису SMS")
    except (OSError, ValueError):
        fail(503, "Сервис SMS недоступен")


def challenge(db, req, u, phone, purpose):
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone):
        fail(400, "Номер в международном формате, например +49…")
    throttle(db, "sms:user:" + str(u["id"]), 1, 60)
    throttle(db, "sms:tel:" + phone, 4, 3600)
    throttle(db, "sms:ip:" + ip(req), 8, 3600)
    throttle(db, "sms:site", max(SMS_CAP, 1), 86400)
    result = twilio("Verifications", {"To": phone, "Channel": "sms"})
    sid = result.get("sid")
    if not sid or result.get("status") != "pending":
        fail(503, "SMS не отправлено")
    token = secrets.token_urlsafe(36)
    db.execute(
        "INSERT OR REPLACE INTO challenges(hash,uid,phone,purpose,sid,expires) VALUES(?,?,?,?,?,?)",
        (digest(token), u["id"], phone, purpose, sid, now() + 300),
    )
    return {"challenge": token, "masked": "••• " + phone[-3:]}


def verify_sms(db, data, purpose, uid=None):
    key = digest(clean(data.get("challenge"), 100, 10))
    code = clean(data.get("code"), 10, 4)
    if not code.isdigit():
        fail(400, "Проверьте код")
    with tx(db):
        c = one(
            db,
            "SELECT * FROM challenges WHERE hash=? AND purpose=? AND tries<5 AND expires>?",
            key,
            purpose,
            now(),
        )
        if not c or (uid and c["uid"] != uid):
            fail(403, "Нужен новый код")
        db.execute("UPDATE challenges SET tries=tries+1 WHERE hash=?", (key,))
    result = twilio("VerificationCheck", {"VerificationSid": c["sid"], "Code": code})
    if (
        result.get("status") != "approved"
        or result.get("sid") != c["sid"]
        or result.get("to") != c["phone"]
    ):
        fail(403, "Неверный код")
    if db.execute("DELETE FROM challenges WHERE hash=? AND expires>?", (key, now())).rowcount != 1:
        fail(403, "Код уже использован")
    return c


class Guard:
    """Fail closed before multipart parsing. No CORS. Cap streamed bytes even for chunked bodies."""

    def __init__(self, app):
        self.app = app
        import asyncio

        self.sem = asyncio.Semaphore(3)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        path = scope["path"]
        is_upload = path in (UPLOAD_PATH, AVATAR_PATH) and scope["method"] == "POST"

        async def reject(status, detail):
            await JSONResponse({"detail": detail}, status)(scope, receive, send)

        if any(len(n) > 18 for n in re.findall(r"(?:^|/)([0-9]+)(?=/|$)", path)):
            return await reject(400, "Недопустимый номер")
        if headers.get("host", "").lower() != HOST:
            return await reject(400, "Недопустимый адрес сайта")
        if scope["method"] not in ("GET", "HEAD"):
            if (
                headers.get("origin") not in (None, ORIGIN)
                or headers.get("sec-fetch-site") == "cross-site"
            ):
                return await reject(403, "Сторонний запрос")
            bearer = path == UPLOAD_PATH and headers.get("authorization", "").startswith(
                "Bearer ut_"
            )
            if not bearer and headers.get("x-unitok") != "1":
                return await reject(403, "Открывайте форму в Unitok")
            if is_upload:
                if self.sem.locked():
                    return await reject(429, "Обработчик занят, повторите позже")
                if not headers.get("content-type", "").startswith("multipart/form-data"):
                    return await reject(415, "Требуется multipart/form-data")
                db = connect()
                try:
                    req = Request(scope)
                    if path == AVATAR_PATH:
                        if headers.get("authorization"):
                            return await reject(403, "Требуется личный вход")
                        u = user(db, req)
                        throttle(db, "avatar:" + str(u["id"]), 8, 3600)
                    else:
                        u, _ = publisher(db, req)
                    throttle(db, "send:" + str(u["id"]), 18, 3600)
                    throttle(db, "media:" + ip(req), 40, 3600)
                except HTTPException as e:
                    return await reject(e.status_code, e.detail)
                finally:
                    db.close()
            elif headers.get("content-type", "").split(";")[0] != "application/json":
                return await reject(415, "Требуется JSON")
        limit = (MAX_AVATAR if path == AVATAR_PATH else MAX_UPLOAD) + 65536 if is_upload else 16384
        size = headers.get("content-length", "0")
        if not size.isdigit() or len(size) > 12 or int(size) > limit:
            return await reject(413, "Файл или запрос слишком большой")
        total = 0

        async def limited():
            nonlocal total
            msg = await receive()
            total += len(msg.get("body", b""))
            if total > limit:
                fail(413, "Превышен допустимый размер")
            return msg

        async def safe(msg):
            if msg["type"] == "http.response.start":
                msg["headers"] = list(msg["headers"]) + [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"cross-origin-resource-policy", b"same-origin"),
                    (
                        b"permissions-policy",
                        b"camera=(), microphone=(), geolocation=()",
                    ),
                    (
                        b"content-security-policy",
                        b"default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
                    ),
                    (
                        b"cache-control",
                        b"no-store" if path.startswith(("/api", "/media")) else b"no-cache",
                    ),
                ]
            await send(msg)

        if is_upload:
            async with self.sem:
                return await self.app(scope, limited, safe)
        return await self.app(scope, limited, safe)
