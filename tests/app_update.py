"""Verify the scope and rollback of --app-only without Docker or external services."""

import hashlib
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy import setup as tool


class AppUpdate(unittest.TestCase):
    def simulate(self, failure=None):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {}, clear=True):
            base = Path(work)
            site = "a" * 32
            plan = dict(
                host="test.example",
                public=443,
                inner=18443,
                method="sni",
                origin="https://test.example",
            )
            (base / "state").mkdir()
            (base / "jobs").mkdir()
            heartbeat = base / "jobs" / "health"
            heartbeat.touch()
            os.utime(heartbeat, (3, 3))
            protected = ("Caddyfile", "owner-link.txt", "plan.json", "runtime.env", "settings.env")
            for name in protected:
                (base / name).write_text("unchanged")
            db = base / "state" / "unitok.sqlite"
            with closing(sqlite3.connect(db)) as sql:
                sql.execute("CREATE TABLE meta(k, v)")
                sql.execute("INSERT INTO meta VALUES('site', ?)", (site,))
                sql.commit()
            original = {
                name: hashlib.sha256(name.encode()).hexdigest()
                for name in ("unitok-api", "unitok-worker")
            }
            containers = dict(original)
            calls = []

            def run(*cmd, **opts):
                self.assertEqual(cmd[0], "docker")
                self.assertNotIn("unitok-https", cmd)
                self.assertNotIn("NET_BIND_SERVICE", cmd)
                self.assertNotIn("--publish", cmd)
                calls.append(cmd)
                operation = cmd[1]
                if operation == "inspect":
                    if cmd[-1] not in containers:
                        return ""
                    return containers[cmd[-1]] if cmd[-2] == "{{.Id}}" else "v1"
                if operation == "run":
                    name = cmd[cmd.index("--name") + 1]
                    self.assertIn(name, original)
                    self.assertNotIn(name, containers)
                    containers[name] = hashlib.sha256((name + "new").encode()).hexdigest()
                    if name == "unitok-worker":
                        self.assertIn("none", cmd)
                        if failure != "worker_dead":
                            heartbeat.touch()
                    else:
                        self.assertIn("127.0.0.1", cmd)
                        self.assertIn("18443", cmd)
                    if failure == name:
                        raise tool.Stop("CONTAINER_FAILED")
                elif operation == "rename":
                    name = next(k for k, v in containers.items() if v == cmd[2])
                    self.assertNotIn(cmd[3], containers)
                    containers[cmd[3]] = containers.pop(name)
                elif operation == "rm":
                    name = next(k for k, v in containers.items() if v == cmd[-1])
                    containers.pop(name)
                elif operation in ("start", "stop"):
                    self.assertIn(cmd[-1], original.values())
                else:
                    self.assertIn(operation, ("info", "build"))
                return 0

            def health(p, secure):
                if secure and failure == "bad_site" and containers != original:
                    return "b" * 32
                return site

            with (
                patch.object(tool, "BASE", base),
                patch.object(tool, "run", run),
                patch.object(tool, "free", lambda port: port == 18443),
                patch.object(tool, "configure", side_effect=AssertionError("modified config")),
                patch.object(tool, "health", health),
                patch("time.sleep"),
            ):
                if failure:
                    with self.assertRaises(tool.Stop):
                        tool.upgrade_app(plan)
                    self.assertEqual(containers, original)
                    self.assertEqual(sum(cmd[1] == "start" for cmd in calls), 2)
                else:
                    tool.upgrade_app(plan)
                    self.assertEqual(set(containers), set(original))
                    self.assertTrue(set(containers.values()).isdisjoint(original.values()))
            (backup,) = base.glob("before-app-*.sqlite")
            with closing(sqlite3.connect(backup)) as sql:
                self.assertEqual(sql.execute("SELECT v FROM meta").fetchone()[0], site)
            for name in protected:
                self.assertEqual((base / name).read_text(), "unchanged")

    def test_scoped_update(self):
        self.simulate()

    def test_rollback(self):
        for failure in ("unitok-worker", "unitok-api", "worker_dead", "bad_site"):
            with self.subTest(failure=failure):
                self.simulate(failure)

    def test_no_remote_or_fresh_install(self):
        with patch.object(tool, "run", side_effect=AssertionError("unexpected command")):
            with self.assertRaises(tool.Stop):
                tool.upgrade_app(None)
            with patch.dict(os.environ, {"DOCKER_HOST": "tcp://example.org:2376"}):
                with self.assertRaises(tool.Stop):
                    tool.upgrade_app({"method": "sni"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
