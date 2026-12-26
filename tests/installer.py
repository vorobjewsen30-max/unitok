"""Offline installer tests. No root privileges or container engine needed."""

import contextlib
import hashlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy import setup as tool


class Installer(unittest.TestCase):
    def simulate_client(
        self, split=True, installed_engine=True, installed_client=False, install_ok=True
    ):
        calls = []
        present = {"apt-get", "apt-cache", "systemctl"}
        if installed_engine:
            present.add("dockerd")
        if installed_client:
            present.add("docker")

        def locate(name):
            return "/usr/bin/" + name if name in present else None

        def simulate(*args, **kwargs):
            calls.append(args)
            if args[0] == "apt-cache":
                return ("Package: " + args[-1] + "\n") if split else ""
            if "install" in args and install_ok:
                if ("docker-cli" if split else "docker.io") in args:
                    present.add("docker")
            if args[0] == "docker":
                self.assertIn("docker", present)
            if args[1:3] == ("context", "inspect"):
                return '[{"Endpoints":{"docker":{"Host":"unix:///var/run/docker.sock"}}}]'
            return 0

        with (
            patch.dict(os.environ, {"DOCKER_HOST": ""}),
            patch.object(tool.shutil, "which", locate),
            patch.object(tool, "run", simulate),
            patch.object(Path, "is_file", return_value=installed_engine),
        ):
            tool.docker()
        return calls

    def test_debian13_retry_installs_missing_client_without_restarting_daemon(self):
        calls = self.simulate_client()
        install = next(a for a in calls if "install" in a)
        self.assertIn("docker-cli", install)
        self.assertIn("docker-buildx", install)
        self.assertIn("--no-remove", install)
        self.assertNotIn("docker.io", install)
        self.assertFalse(any(c[0] == "systemctl" for c in calls))
        self.assertEqual(calls[-1][:2], ("docker", "info"))

    def test_debian13_new_and_older_bundled_packages(self):
        for split in (True, False):
            calls = self.simulate_client(split=split, installed_engine=False)
            install = next(a for a in calls if "install" in a)
            self.assertIn("docker.io", install)
            self.assertEqual("docker-cli" in install, split)
            self.assertIn(("systemctl", "enable", "--now", "docker.service"), calls)

    def test_existing_docker_not_modified(self):
        calls = self.simulate_client(installed_client=True)
        self.assertTrue(all(c[0] == "docker" for c in calls))

    def test_missing_client_has_specific_status(self):
        with self.assertRaisesRegex(tool.Stop, "^DOCKER_CLI_MISSING$"):
            self.simulate_client(install_ok=False)

    def test_remote_context_never_used(self):
        with (
            patch.dict(os.environ, {"DOCKER_HOST": "tcp://example.org:2376"}),
            patch.object(tool, "run") as run,
        ):
            with self.assertRaisesRegex(tool.Stop, "LOCAL_DOCKER_REQUIRED"):
                tool.docker()
            run.assert_not_called()

    def test_start_stopped_service_and_retry(self):
        responses = [
            0,
            '[{"Endpoints":{"docker":{"Host":"unix:///var/run/docker.sock"}}}]',
            1,
            3,
            0,
            0,
        ]
        with (
            patch.dict(os.environ, {"DOCKER_HOST": ""}),
            patch.object(tool.shutil, "which", return_value="/usr/bin/docker"),
            patch.object(tool, "run", side_effect=responses) as run,
            patch("time.sleep"),
        ):
            tool.docker()
            run.assert_any_call("systemctl", "start", "docker.service")
            self.assertEqual(run.call_args.args[:2], ("docker", "info"))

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
