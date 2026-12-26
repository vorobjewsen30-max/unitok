"""Offline installer tests. No root privileges or container engine needed."""

import contextlib
import hashlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy import setup as tool


class Installer(unittest.TestCase):
    def test_select(self):
        for busy, method, port in [
            (set(), "http", 6767),
            ({80}, "alpn", 6767),
            ({443}, "http", 6767),
            ({6767}, "http", 18443),
            ({80, 443, 6767, 18443}, "waiting", 19443),
        ]:
            with patch.object(tool, "free", lambda p: p not in busy):
                plan = tool.plan("unitok.example.org")
                self.assertEqual((plan["method"], plan["public"]), (method, port))
                self.assertNotEqual(plan["public"], plan["inner"])
                self.assertNotIn(plan["inner"], busy)
        with self.assertRaises(tool.Stop):
            tool.plan("x.example.org\n injected")
        with self.assertRaises(tool.Stop):
            tool.plan("127.0.0.1")
        with patch.object(tool, "free", lambda p: p not in {80, 443}):
            self.assertEqual(tool.plan("clips.example.org", proxy=True)["method"], "proxy")

    def test_secrets_and_status(self):
        with (
            tempfile.TemporaryDirectory() as working,
            patch.object(tool, "BASE", Path(working)),
            patch("os.chown"),
        ):
            with patch.object(tool, "free", lambda p: True):
                plan = tool.plan("unitok.example.org")
            tool.configure(plan)
            token = (tool.BASE / "owner.secret").read_text()
            tool.configure(plan)
            self.assertEqual(token, (tool.BASE / "owner.secret").read_text())
            self.assertIn(
                hashlib.sha256(token.encode()).hexdigest(), (tool.BASE / "runtime.env").read_text()
            )
            self.assertNotIn(token, (tool.BASE / "runtime.env").read_text())
            self.assertEqual((tool.BASE / "owner-link.txt").stat().st_mode & 0o777, 0o600)
            s = io.StringIO()
            with contextlib.redirect_stdout(s), patch.object(tool, "health", lambda p, v: "a" * 32):
                tool.status(plan, 1)
            self.assertIn("UNITOK_STATUS=READY", s.getvalue())
            self.assertNotIn(token, s.getvalue())
            self.assertNotIn("invite", s.getvalue())
            self.assertNotIn(token, tool.caddyfile(plan))

    def test_commands(self):
        calls = []

        def record(*args, **kwargs):
            calls.append([str(x) for x in args])
            if "inspect" in args and "{{.State.Running}}" in args:
                return "true"
            if kwargs.get("read"):
                return ""
            return 0

        with (
            tempfile.TemporaryDirectory() as w,
            patch.object(tool, "BASE", Path(w)),
            patch.object(tool, "free", lambda p: True),
            patch.object(tool, "run", record),
            patch.object(tool, "docker"),
            patch("os.chown"),
            patch("time.sleep"),
            patch.object(tool, "health", lambda p, v: "b" * 32),
        ):
            tool.deploy(tool.plan("unitok.example.org"))
            worker = next(a for a in calls if "--name" in a and "unitok-worker" in a)
            self.assertIn("none", worker)
            self.assertFalse(any("/state" in s or "env-file" in s for s in worker))
            self.assertTrue(any("unitok-api" in a and "127.0.0.1" in a for a in calls))
            self.assertTrue(any("unitok-https" in a and "NET_BIND_SERVICE" in a for a in calls))


if __name__ == "__main__":
    unittest.main(verbosity=2)
