"""End-to-end API checks in a disposable directory. No real SMS or VDS."""

import hashlib
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
tmp = tempfile.TemporaryDirectory()
os.environ.update(
    UNITOK_DATA=tmp.name,
    UNITOK_JOBS=tmp.name + "/jobs",
    UNITOK_ORIGIN="http://127.0.0.1:8080",
    UNITOK_INVITE_HASH=hashlib.sha256(b"local-example-only").hexdigest(),
    UNITOK_SAMPLES="1",
)
from fastapi.testclient import TestClient
from server.db import connect
from server.main import app


def client():
    return TestClient(app, base_url=os.environ["UNITOK_ORIGIN"], headers={"X-Unitok": "1"})


pwd = "only-in-disposable-test"


def start():
    p = subprocess.Popen([sys.executable, str(ROOT / "server" / "worker.py")])
    for n in range(60):
        if (Path(tmp.name) / "jobs" / "health").is_file():
            return p
        time.sleep(0.1)
    p.terminate()
    raise RuntimeError("decoder failed to start")


def good(res):
    assert res.is_success, (res.status_code, res.text[:300])
    return res.json()


def post(c, path, **data):
    return good(c.post("/api/" + path, json=data))


def get(c, path):
    return good(c.get("/api/" + path))


def register(c, name, **extra):
    return post(c, "register", username=name, password=pwd, **extra)


class Checks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker = start()
        cls.ctx = client()
        cls.ctx.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)
        cls.worker.terminate()
        cls.worker.wait()
        tmp.cleanup()

    def test_accounts_media(self):
        admin, alice, bob, agent = client(), client(), client(), client()
        self.assertEqual(get(alice, "me")["user"], None)
        self.assertEqual(
            alice.post(
                "/api/register", json=dict(username="@ArseniiMC11", password=pwd)
            ).status_code,
            403,
        )
        self.assertEqual(
            alice.post(
                "/api/register", json={}, headers={"Origin": "https://other.invalid"}
            ).status_code,
            403,
        )
        self.assertEqual(alice.get("/api/feed", headers={"Host": "other.invalid"}).status_code, 400)
        self.assertEqual(alice.get("/api/moderation").status_code, 401)
        self.assertEqual(alice.get("/api/feed").headers["x-frame-options"], "DENY")
        self.assertEqual(len(get(alice, "feed")["items"]), 4)
        owner = register(admin, "@ArseniiMC11", invite="local-example-only")
        self.assertEqual(owner["owner"], 0)
        self.assertEqual(admin.get("/api/moderation").status_code, 403)
        self.assertEqual(post(admin, "owner/claim", password=pwd)["owner"], 1)
        self.assertEqual(admin.post("/api/owner/claim", json={"password": pwd}).status_code, 403)
        a = register(alice, "alice", owner=True, role="admin")
        b = register(bob, "bob")
        self.assertEqual(a["owner"], 0)
        self.assertEqual(alice.post("/api/owner/claim", json={"password": pwd}).status_code, 403)
        self.assertEqual(alice.get("/api/moderation").status_code, 403)
        self.assertEqual(alice.post("/api/moderation/user/1/ban", json={}).status_code, 403)
        self.assertEqual(
            alice.post(
                "/api/v1/posts", files={"file": ("a.jpg", b"plain text", "image/jpeg")}
            ).status_code,
            422,
        )
        self.assertEqual(
            agent.post("/api/v1/posts", files={"file": ("a.jpg", b"x")}).status_code, 401
        )
        photo = (ROOT / "samples/dog.jpg").read_bytes()
        files = {"file": ("../../bad.jpg", photo, "image/jpeg")}
        item = good(
            alice.post(
                "/api/v1/posts", files=files, data={"caption": "<script>alert(1)</script> Тест"}
            )
        )
        pid = item["id"]
        self.assertEqual(item["status"], "pending")
        self.assertFalse(item["url"])
        self.assertEqual(bob.get("/media/%d/play" % pid).status_code, 404)
        self.assertEqual(bob.get("/api/feed?pid=%d" % pid).status_code, 404)
        self.assertEqual(bob.post("/api/remove/post/%d" % pid, json={}).status_code, 403)
        self.assertEqual(
            bob.post("/api/moderation/post/%d/approve" % pid, json={}).status_code, 403
        )
        self.assertEqual(get(admin, "moderation")["posts"][0]["id"], pid)
        post(admin, f"moderation/post/{pid}/approve")
        self.assertTrue(
            bob.get(f"/media/{pid}/download")
            .headers["content-disposition"]
            .startswith("attachment")
        )
        self.assertEqual(get(bob, "feed?q=тест")["items"][0]["id"], pid)
        self.assertNotIn("<script>alert", bob.get("/p/" + str(pid)).text)
        self.assertEqual(post(bob, f"posts/{pid}/react", kind="like", on=True)["count"], 1)
        self.assertEqual(post(bob, f"posts/{pid}/react", kind="like", on=True)["count"], 1)
        post(bob, f"posts/{pid}/react", kind="save", on=True)
        self.assertEqual(get(bob, "feed?mode=saved")["items"][0]["id"], pid)
        post(bob, f"links/{a['id']}/follow", on=True)
        self.assertTrue(get(bob, "feed?mode=following")["items"])
        c = post(bob, f"posts/{pid}/comments", body="Привет")
        self.assertFalse(get(alice, f"posts/{pid}/comments")["items"])
        post(admin, "moderation/comment/%s/approve" % c["id"])
        self.assertEqual(get(alice, f"posts/{pid}/comments")["items"][0]["body"], "Привет")
        post(alice, "report/comment/%d" % c["id"], reason="Проверка")
        self.assertEqual(get(admin, "moderation")["reports"][0]["author"], b["id"])
        post(alice, "links/%s/block" % b["id"], on=True)
        self.assertEqual(bob.get("/media/%d/cover" % pid).status_code, 404)
        self.assertFalse(get(alice, f"posts/{pid}/comments")["items"])
        post(alice, "links/%s/block" % b["id"], on=False)
        authkey = post(admin, "keys", password=pwd, label="MCP")["key"]
        agent.headers.update({"Authorization": "Bearer " + authkey})
        agent.headers.pop("x-unitok")
        self.assertIsNone(get(agent, "me")["user"])
        self.assertEqual(agent.get("/api/moderation").status_code, 401)
        self.assertEqual(agent.post("/api/profile", json={"owner": True}).status_code, 403)
        self.assertEqual(agent.get("/api/v1/posts/%s" % pid).status_code, 404)
        # Avatars are absent from the feed as standalone posts. Pending content stays private.
        square = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(ROOT / "samples/dog.jpg"),
                "-vf",
                "scale=512:512",
                "-frames:v",
                "1",
                "-threads",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "-",
            ]
        )
        avatar = {"file": ("profile.jpg", square, "image/jpeg")}
        self.assertEqual(agent.post("/api/avatar", files=avatar).status_code, 403)
        self.assertEqual(client().post("/api/avatar", files=avatar).status_code, 401)
        self.assertEqual(
            alice.post("/api/avatar", files={"file": ("a.jpg", b"text")}).status_code, 422
        )
        self.assertEqual(
            alice.post("/api/avatar", files={"file": ("a.jpg", b"x" * 2300000)}).status_code, 413
        )
        self.assertEqual(good(alice.post("/api/avatar", files=avatar))["status"], "pending")
        waiting = get(admin, "moderation")["avatars"][0]
        path = "/api/avatar/" + waiting["picture"]
        self.assertEqual(get(alice, "me")["pending_picture"], waiting["picture"])
        self.assertNotIn(waiting["picture"], str(get(bob, "profile/" + str(a["id"]))))
        self.assertEqual(bob.get(path).status_code, 404)
        self.assertEqual(client().get(path).status_code, 404)
        self.assertEqual(alice.get(path).status_code, 200)
        self.assertEqual(admin.get(path).status_code, 200)
        self.assertEqual(
            bob.post(f"/api/moderation/avatar/{waiting['id']}/approve", json={}).status_code, 403
        )
        good(alice.post("/api/avatar", files=avatar))
        self.assertEqual(
            admin.post(f"/api/moderation/avatar/{waiting['id']}/approve", json={}).status_code, 404
        )
        self.assertEqual(alice.get(path).status_code, 404)
        queue = get(admin, "moderation")["avatars"][0]
        post(admin, f"moderation/avatar/{queue['id']}/approve")
        path = "/api/avatar/" + queue["picture"]
        self.assertEqual(bob.get(path).headers["content-type"], "image/jpeg")
        self.assertEqual(get(bob, "feed?pid=" + str(pid))["items"][0]["picture"], queue["picture"])
        self.assertEqual(get(alice, "me")["user"]["picture"], queue["picture"])
        post(alice, f"links/{b['id']}/block", on=True)
        self.assertEqual(bob.get(path).status_code, 404)
        post(alice, f"links/{b['id']}/block", on=False)
        good(alice.post("/api/avatar", files=avatar))
        other = get(admin, "moderation")["avatars"][0]
        post(admin, f"moderation/avatar/{other['id']}/reject")
        self.assertEqual(alice.get("/api/avatar/" + other["picture"]).status_code, 404)
        self.assertEqual(bob.get(path).status_code, 200)
        post(alice, "avatar/remove")
        self.assertEqual(admin.get(path).status_code, 404)
        self.assertEqual(good(admin.post("/api/avatar", files=avatar))["status"], "public")
        post(admin, "avatar/remove")
        video = (ROOT / "samples/dawn.mp4").read_bytes()
        clip = good(
            agent.post(
                "/api/v1/posts",
                files={"file": ("clip.mp4", video, "video/mp4")},
                data={"caption": "В небе"},
            )
        )
        self.assertEqual(clip["status"], "pending")
        self.assertEqual(get(agent, "v1/posts/%s" % clip["id"])["status"], "pending")
        post(admin, "moderation/post/%d/approve" % clip["id"])
        self.assertEqual(get(agent, "v1/posts/%s" % clip["id"])["status"], "public")
        rng = agent.get("/media/%s/play" % clip["id"], headers={"Range": "bytes=0-63"})
        self.assertEqual((rng.status_code, len(rng.content)), (206, 64))
        kid = get(admin, "keys")[0]["id"]
        self.assertEqual(alice.post("/api/keys/%d/revoke" % kid, json={}).status_code, 404)
        post(admin, "keys/%d/revoke" % kid)
        self.assertEqual(agent.post("/api/v1/posts", files=files).status_code, 401)
        self.assertEqual(agent.get("/api/v1/posts/%s" % clip["id"]).status_code, 401)
        post(alice, "remove/post/%d" % pid)
        self.assertEqual(alice.get("/media/%s/play" % pid).status_code, 404)
        post(admin, "moderation/user/%d/ban" % b["id"])
        self.assertIsNone(get(bob, "me")["user"])
        post(admin, "moderation/user/%d/unban" % b["id"])
        self.assertTrue(get(alice, "notices") is not None)
        post(alice, "logout")
        self.assertIsNone(get(alice, "me")["user"])

    def test_sms_mock(self):
        c = client()
        register(c, "smsuser")
        phone = "+491234567890"

        def mock(path, params):
            return {
                "sid": "VEtest",
                "status": (
                    "pending"
                    if path == "Verifications"
                    else ("approved" if params.get("Code") == "123456" else "pending")
                ),
                "to": phone,
            }

        with patch("server.security.twilio", mock):
            setup = post(c, "security/sms", phone=phone, password=pwd)
            self.assertEqual(
                c.post(
                    "/api/security/sms/check",
                    json=dict(challenge=setup["challenge"], code="000000"),
                ).status_code,
                403,
            )
            code = post(c, "security/sms/check", challenge=setup["challenge"], code="123456")[
                "recovery"
            ]
            self.assertTrue(get(c, "me")["user"]["sms"])
            post(c, "logout")
            db = connect()
            db.execute("DELETE FROM limits")
            db.close()
            step = post(c, "login", username="smsuser", password=pwd)
            self.assertFalse(get(c, "me")["user"])
            post(c, "login/check", challenge=step["challenge"], code="123456")
            self.assertEqual(
                c.post(
                    "/api/login/check", json=dict(challenge=step["challenge"], code="123456")
                ).status_code,
                403,
            )
            post(c, "logout")
            self.assertTrue(
                post(c, "login", username="smsuser", password=pwd, recovery=code)["recovered"]
            )
            self.assertFalse(get(c, "me")["user"]["sms"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
