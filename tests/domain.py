"""Offline checks for connecting a running Unitok install to a new hostname."""

import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy import domain as d
from deploy import setup as t

HOST = "clips.example.test"
HAPROXY = """global
    maxconn 1024
defaults
    mode tcp
frontend inbound
    bind *:443
    tcp-request inspect-delay 5s
    tcp-request content accept if { req.ssl_hello_type 1 }
    use_backend example if { req.ssl_sni -i other.example.test }
    default_backend example
backend example
    server existing 127.0.0.1:23456
"""
P = dict(
    method="sni",
    host=HOST,
    origin="https://" + HOST,
    public=443,
    edge=6767,
    challenge=999,
    inner=18443,
)
ALT = dict(P, method="domain-port", public=6767, origin=P["origin"] + ":6767")
ALT.pop("edge")
OLD = dict(
    method="waiting",
    host="198.51.100.10",
    origin="https://198.51.100.10:6767",
    public=6767,
    inner=18443,
)


class Domain(unittest.TestCase):
    def test_sni_route(self):
        new = d.patch_ha(HAPROXY, P, t.Stop)
        rule = (
            "    use_backend unitok_private_tls if { dst_port 443 } { req.ssl_sni -i "
            + HOST
            + " }\n"
        )
        self.assertIn(rule, new)
        self.assertTrue(new.replace(rule, "").startswith(HAPROXY))
        self.assertIn("127.0.0.1:6767 send-proxy-v2", new)
        self.assertLess(new.index(rule), new.index("use_backend example"))
        self.assertIn("listen 80;", d.site_config(P))
        self.assertNotIn("default_server", d.site_config(P))
        self.assertIn("127.0.0.1:999", d.site_config(P))
        self.assertIn("bind 127.0.0.1", t.caddyfile(P))
        self.assertIn("proxy_protocol", t.caddyfile(P))
        self.assertNotIn("proxy_protocol", t.caddyfile(ALT))
        self.assertNotIn("profile shortlived", t.caddyfile(P))
        self.assertIn("return 308 https://" + HOST + ":6767$request_uri", d.site_config(ALT))

    def test_skip_incompatible_frontends(self):
        for bad in (
            "defaults\n    mode http\n",
            HAPROXY.replace("*:443", "*:443 ssl crt example.pem"),
            HAPROXY.replace("mode tcp", "mode http"),
            HAPROXY.replace("inspect-delay", "another-action"),
            HAPROXY.replace("other.example.test", HOST),
            HAPROXY.replace("req.ssl_hello_type", "req.len"),
            HAPROXY + HAPROXY,
            HAPROXY.replace("*:443", "127.0.0.1:443"),
            HAPROXY.replace("*:443", "*:443 accept-proxy"),
        ):
            with self.assertRaises(t.Stop):
                d.patch_ha(bad, P, t.Stop)

    def test_dns_unchanged(self):
        with (
            patch.object(socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("192.0.2.1", 80))]),
            patch.object(t, "run") as call,
        ):
            with self.assertRaisesRegex(t.Stop, "DNS_IPV4_MISMATCH"):
                d.preflight(t, OLD, HOST, 0)
            call.assert_not_called()

    def test_connected_and_rollback(self):
        for p in (P, ALT):
            for failure in (
                "VALIDATE_NGINX",
                "TEST_HTTP_CHALLENGE",
                "ISSUE_CERTIFICATE",
                "SWITCH_UNITOK_ORIGIN",
                "VERIFY_HTTPS_ROUTE",
                None,
            ):
                with self.subTest(method=p["method"], failure=failure):
                    self.simulate(p, failure)

    def simulate(self, p, failure):
        with tempfile.TemporaryDirectory() as work, contextlib.ExitStack() as stack:
            root = Path(work)
            ha = root / "haproxy.cfg"
            ha.write_text(HAPROXY)
            nginx = root / "zz-unitok-acme.conf"
            stack.enter_context(patch.object(t, "BASE", root))
            stack.enter_context(patch.object(d, "ingress", return_value=(ha, "proxy.service")))
            stack.enter_context(patch.object(os, "chown"))
            t.configure(OLD)
            (root / "status.py").write_text("previous")
            secret = (root / "owner.secret").read_text()
            previous = {k: (root / k).read_bytes() for k in d.FILES}
            originals = (
                (HAPROXY.encode(), d.patch_ha(HAPROXY, p, t.Stop).encode())
                if p is P
                else (None, None)
            )
            site = "a" * 32
            calls = []

            def run(*a, **kw):
                calls.append(a)
                if (
                    a[:2] == ("nginx", "-t")
                    and failure == "VALIDATE_NGINX"
                    and not kw.get("optional")
                ):
                    raise t.Stop(failure)
                if (
                    a[:2] == ("docker", "run")
                    and "unitok-api" in a
                    and failure == "SWITCH_UNITOK_ORIGIN"
                ):
                    raise t.Stop(failure)
                return 0

            stack.enter_context(patch.object(t, "run", run))
            stack.enter_context(
                patch.object(
                    d,
                    "preflight",
                    return_value=(p, site, "image", nginx, ha, "proxy.service", *originals),
                )
            )
            stack.enter_context(
                patch.object(
                    d,
                    "verify_bridge",
                    side_effect=t.Stop(failure) if failure == "TEST_HTTP_CHALLENGE" else None,
                )
            )
            stack.enter_context(
                patch.object(
                    d,
                    "wait_certificate",
                    side_effect=t.Stop(failure) if failure == "ISSUE_CERTIFICATE" else None,
                )
            )
            stack.enter_context(
                patch.object(
                    t,
                    "health",
                    lambda info, secure: (
                        None if secure and failure == "VERIFY_HTTPS_ROUTE" else site
                    ),
                )
            )
            stack.enter_context(patch.object(time, "sleep"))
            out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            if failure:
                with self.assertRaises(t.Stop):
                    d.connect(t, OLD, HOST, 0 if p is P else 6767)
                self.assertEqual(ha.read_text(), HAPROXY)
                self.assertFalse(nginx.exists())
                self.assertIn("UNITOK_ROLLBACK=OK", out.getvalue())
                self.assertEqual(previous, {k: (root / k).read_bytes() for k in d.FILES})
                if failure in ("SWITCH_UNITOK_ORIGIN", "VERIFY_HTTPS_ROUTE"):
                    self.assertIn(("docker", "start", "unitok-api"), calls)
            else:
                self.assertEqual(d.connect(t, OLD, HOST, 0 if p is P else 6767), p)
                self.assertEqual(json.loads((root / "plan.json").read_text()), p)
                self.assertEqual(nginx.read_text(), d.site_config(p))
                self.assertEqual(
                    (root / "owner-link.txt").read_text(), p["origin"] + "/#invite=" + secret + "\n"
                )
                self.assertIn(
                    "UNITOK_ORIGIN=" + p["origin"] + "\n", (root / "runtime.env").read_text()
                )
                self.assertIn(("docker", "rm", "unitok-api-prior"), calls)
            if p is ALT:
                self.assertEqual(ha.read_text(), HAPROXY)
                self.assertFalse(any("haproxy" in call for call in calls))
            self.assertNotIn(secret, out.getvalue())
            self.assertFalse(any("unitok-worker" in call or "restart" in call for call in calls))

    def test_select_live_nondefault_ingress(self):
        with tempfile.TemporaryDirectory() as work, contextlib.ExitStack() as stack:
            root = Path(work)
            cfg = root / "custom-ingress.cfg"
            cfg.write_text(HAPROXY)
            for pid in ("425", "908"):
                proc = root / pid
                proc.mkdir()
                (proc / "comm").write_text("haproxy\n")
                (proc / "cmdline").write_bytes(
                    b"haproxy\0-Ws\0-f\0" + os.fsencode(cfg) + b"\0-p\0/run/pid\0"
                )
                (proc / "status").write_text("Name:\thaproxy\nPPid:\t425\n")
                (proc / "cgroup").write_text("0::/system.slice/sample-proxy.service\n")

            def run(*a, **kw):
                if a[0] == "ss":
                    return 'LISTEN 0 512 0.0.0.0:443 0.0.0.0:* users:(("haproxy",pid=908,fd=8))'
                if "MainPID" in a:
                    return "425"
                if "CanReload" in a:
                    return "yes"
                return 0

            stack.enter_context(patch.object(d, "PROC", root))
            stack.enter_context(patch.object(d, "HA_DIR", root))
            stack.enter_context(patch.object(t, "run", run))
            real_stat = Path.stat

            def simulated(path, *a, **kw):
                st = real_stat(path, *a, **kw)
                return os.stat_result((*st[:4], 0, *st[5:]))

            stack.enter_context(patch.object(Path, "stat", simulated))
            self.assertEqual(d.ingress(t), (cfg, "sample-proxy.service"))
            (root / "425" / "cmdline").write_bytes(b"haproxy\0-f\0/etc/haproxy/haproxy.cfg\0")
            with self.assertRaisesRegex(t.Stop, "HAPROXY_MASTER_CONFIG_MISMATCH"):
                d.ingress(t)

    def test_public_status_waiting(self):
        with (
            patch.object(t, "health", return_value="a" * 32),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            with self.assertRaisesRegex(t.Stop, "NEED_PROXY"):
                t.status(OLD, 1)
            self.assertIn("UNITOK_SITE=" + "a" * 32, out.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
