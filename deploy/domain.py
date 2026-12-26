"""Opt-in connection of a waiting Unitok site. All changes happen on the VDS."""

import http.client
import http.server
import ipaddress
import os
import re
import secrets
import shutil
import signal
import socket
import ssl
import tempfile
import threading
import time
from pathlib import Path

NGINX = Path("/etc/nginx")
HA_DIR = Path("/etc/haproxy")
PROC = Path("/proc")
BACKEND = "unitok_private_tls"
CHECK = "/.well-known/acme-challenge/"
FILES = (
    "plan.json",
    "Caddyfile",
    "owner-link.txt",
    "proxy-example.txt",
    "runtime.env",
    "status.py",
)


def site_config(p):
    return """# Unitok - a dedicated name only. TLS terminates in unitok-https.
server {
    listen 80;
    server_name %s;
    location ^~ /.well-known/acme-challenge/ {
        if ($request_method != GET) { return 405; }
        proxy_pass_request_headers off;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_set_header Host %s;
        proxy_cache off;
        proxy_intercept_errors off;
        proxy_connect_timeout 3s;
        proxy_read_timeout 8s;
        proxy_pass http://127.0.0.1:%d;
    }
    location / { return 308 %s$request_uri; }
}
""" % (p["host"], p["host"], p["challenge"], p["origin"])


def patch_ha(src, p, stop):
    """Recognize an existing TCP ClientHello switch. Do not invent a new one."""
    lines = src.splitlines(keepends=True)
    words = [ln.partition("#")[0].split() for ln in lines]
    keywords = set(
        "global defaults frontend listen backend peers userlist resolvers mailers program "
        "cache ring http-errors log-forward crt-store traces fcgi-apps".split()
    )
    blocks = [i for i, w in enumerate(words) if w and w[0] in keywords] + [len(words)]
    if any(w and w[0].startswith(".") for w in words):
        raise stop("HAPROXY_CONDITIONAL_CONFIG")
    if any(BACKEND in " ".join(w) or p["host"] in " ".join(w).lower() for w in words):
        raise stop("HAPROXY_ROUTE_EXISTS")
    mode = "tcp"
    targets = []
    for start, end in zip(blocks, blocks[1:]):
        kind = words[start][0]
        body = [(i, words[i]) for i in range(start + 1, end) if words[i]]
        effective = next((w[1] for _, w in body if w[0] == "mode" and len(w) > 1), mode)
        if kind == "defaults":
            mode = effective
        if kind not in ("frontend", "listen"):
            continue
        binds = [
            w
            for _, w in body
            if len(w) > 1 and w[0] == "bind" and any(x.endswith(":443") for x in w[1].split(","))
        ]
        if not binds:
            continue
        if effective != "tcp" or any(set(w) & {"ssl", "accept-proxy", "quic"} for w in binds):
            raise stop("HAPROXY_NOT_TCP_PASSTHROUGH")
        if not any(
            addr in (":443", "*:443", "0.0.0.0:443") for w in binds for addr in w[1].split(",")
        ):
            raise stop("HAPROXY_NONSTANDARD_BIND")
        if not any(w[:2] == ["tcp-request", "inspect-delay"] for _, w in body):
            raise stop("HAPROXY_NO_INSPECT_DELAY")
        hello = re.compile(r"\breq[._]ssl_(hello_type|sni|ver)\b")
        aliases = {
            w[1] for _, w in body if w[0] == "acl" and len(w) > 2 and hello.search(" ".join(w[2:]))
        }
        if not any(
            w[:2] == ["tcp-request", "content"]
            and (hello.search(" ".join(w)) or aliases.intersection(w[2:]))
            for _, w in body
        ):
            raise stop("HAPROXY_NO_CLIENTHELLO")
        targets.append(
            next((i for i, w in body if w[0] in ("use_backend", "default_backend")), end)
        )
    if len(targets) != 1:
        raise stop("HAPROXY_FRONTEND_UNCLEAR")
    idx = targets[0]
    line = "    use_backend %s if { dst_port 443 } { req.ssl_sni -i %s }\n" % (BACKEND, p["host"])
    return (
        "".join(lines[:idx]).rstrip("\r\n")
        + "\n"
        + line
        + "".join(lines[idx:])
        + "\n# Unitok private listener, proxy protocol from local HAProxy\n"
        "backend %s\n    mode tcp\n    timeout connect 5s\n    timeout server 320s\n"
        "    server unitok 127.0.0.1:%d send-proxy-v2\n" % (BACKEND, p["edge"])
    )


def nginx_path(t, host):
    """Only add a new file to an enabled directory. Never patch an existing vhost."""
    config = t.run("nginx", "-T", read=True)
    live = re.sub(r"(?m)#.*$", "", config)
    if any(
        host in block.lower().split() for block in re.findall(r"\bserver_name\s+([^;]+);", live)
    ):
        raise t.Stop("NGINX_HOST_EXISTS")
    for folder, mask in (("sites-enabled", "*"), ("sites-enabled", "*.conf"), ("conf.d", "*.conf")):
        path = NGINX / folder
        if not re.search(
            r"(?m)^\s*include\s+(?:/etc/nginx/)?" + re.escape(folder + "/" + mask) + r"\s*;", live
        ):
            continue
        if (
            not path.is_dir()
            or path.is_symlink()
            or path.stat().st_uid
            or path.stat().st_mode & 0o022
        ):
            raise t.Stop("CHECK_NGINX_DIRECTORY")
        result = path / "zz-unitok-acme.conf"
        if os.path.lexists(result):
            raise t.Stop("NGINX_PATH_EXISTS")
        return result
    raise t.Stop("NGINX_NO_INCLUDE")


def check_service(t, unit):
    if t.run("systemctl", "is-active", "--quiet", unit, optional=True):
        raise t.Stop("PROXY_SERVICE_UNAVAILABLE")
    if t.run("systemctl", "show", "-p", "CanReload", "--value", unit, read=True) != "yes":
        raise t.Stop("PROXY_RELOAD_UNAVAILABLE")


def ingress(t):
    """Resolve the actual TCP listener, including master/worker services with a custom -f."""
    listeners = t.run("ss", "-H", "-ltnp", "sport = :443", read=True)
    workers = set(re.findall(r'"haproxy",pid=([1-9][0-9]*)', listeners))
    if not workers:
        raise t.Stop("HAPROXY_LISTENER_NOT_FOUND")
    choices = set()
    for pid in workers:
        root = PROC / pid
        args = (root / "cmdline").read_bytes().split(b"\0")
        if args.count(b"-f") != 1:
            raise t.Stop("HAPROXY_MULTIPLE_CONFIGS")
        config = Path(os.fsdecode(args[args.index(b"-f") + 1]))
        if config.parent != HA_DIR or not re.fullmatch(r"[a-zA-Z0-9_.-]+\.cfg", config.name):
            raise t.Stop("CHECK_HAPROXY_PATH")
        if (
            not config.is_file()
            or config.is_symlink()
            or config.stat().st_uid
            or config.stat().st_mode & 0o022
            or config.stat().st_nlink != 1
            or not HA_DIR.is_dir()
            or HA_DIR.is_symlink()
            or HA_DIR.stat().st_uid
            or HA_DIR.stat().st_mode & 0o022
        ):
            raise t.Stop("CHECK_HAPROXY_FILE")
        groups = (root / "cgroup").read_text()
        units = set(re.findall(r"(?m)/([A-Za-z0-9_][A-Za-z0-9_.@-]*\.service)$", groups))
        if len(units) != 1:
            raise t.Stop("HAPROXY_CUSTOM_SERVICE")
        unit = units.pop()
        main = t.run("systemctl", "show", "-p", "MainPID", "--value", unit, read=True)
        ppid = re.search(r"(?m)^PPid:\s*([0-9]+)$", (root / "status").read_text())
        if main != pid and (not ppid or ppid[1] != main):
            raise t.Stop("HAPROXY_CUSTOM_SERVICE")
        if (PROC / main / "comm").read_text().strip() != "haproxy":
            raise t.Stop("HAPROXY_CUSTOM_SERVICE")
        master_args = (PROC / main / "cmdline").read_bytes().split(b"\0")
        if master_args.count(b"-f") != 1 or master_args[
            master_args.index(b"-f") + 1
        ] != os.fsencode(config):
            raise t.Stop("HAPROXY_MASTER_CONFIG_MISMATCH")
        choices.add((config, unit))
    if len(choices) != 1:
        raise t.Stop("HAPROXY_FRONTEND_UNCLEAR")
    config, unit = choices.pop()
    check_service(t, unit)
    return config, unit


def preflight(t, previous, host, port):
    t.stage("DOMAIN_DNS")
    try:
        ipv4 = {x[4][0] for x in socket.getaddrinfo(host, 80, socket.AF_INET, socket.SOCK_STREAM)}
        old = str(ipaddress.IPv4Address(previous["host"]))
    except (OSError, ValueError):
        raise t.Stop("DNS_NOT_READY")
    if ipv4 != {old}:
        raise t.Stop("DNS_IPV4_MISMATCH")
    try:
        if socket.getaddrinfo(host, 80, socket.AF_INET6, socket.SOCK_STREAM):
            raise t.Stop("CHECK_DOMAIN_IPV6")
    except socket.gaierror as err:
        if err.errno not in (
            socket.EAI_NONAME,
            getattr(socket, "EAI_NODATA", -5),
            getattr(socket, "EAI_ADDRFAMILY", -9),
        ):
            raise t.Stop("DNS_NOT_READY")
    t.stage("CHECK_EXISTING_SITE")
    if not shutil.which("docker"):
        raise t.Stop("MISSING_DOCKER")
    t.docker()
    if not all(t.existing(n) for n in ("unitok-api", "unitok-worker")):
        raise t.Stop("NEED_INSTALLED_SITE")
    if any(t.existing(n) for n in ("unitok-https", "unitok-api-prior", "unitok-https-prior")):
        raise t.Stop("UNFINISHED_UPDATE")
    site = t.health(previous, False)
    if not site:
        raise t.Stop("LOCAL_HEALTH_FAILED")
    image = t.run(
        "docker",
        "inspect",
        "--type",
        "container",
        "--format",
        "{{.Image}}",
        "unitok-api",
        read=True,
    )
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise t.Stop("UNEXPECTED_IMAGE")
    t.stage("CHECK_ROUTES")
    if not shutil.which("nginx") or not port and not shutil.which("haproxy"):
        raise t.Stop("MISSING_PROXY_BINARY")
    check_service(t, "nginx")
    edge = port or previous["public"]
    if edge < 1024 or not t.free(edge):
        raise t.Stop("PORT_IN_USE")
    # Use a privileged loopback socket for HTTP validation whenever possible.
    challenge = next((n for n in range(999, 900, -1) if t.free(n)), None)
    if not challenge:
        raise t.Stop("NO_CHALLENGE_PORT")
    p = dict(
        host=host,
        method="domain-port" if port else "sni",
        public=port or 443,
        origin="https://" + host + (":" + str(port) if port else ""),
        inner=previous["inner"],
        challenge=challenge,
    )
    path = nginx_path(t, host)
    config = unit = original = patched = None
    if not port:
        p["edge"] = edge
        config, unit = ingress(t)
        t.run("haproxy", "-c", "-f", config)
        original = config.read_bytes()
        patched = patch_ha(original.decode(), p, t.Stop).encode()
    return p, site, image, path, config, unit, original, patched


def replace_if_same(t, config, expected, body):
    """Atomic replacement of a root-managed, validated config, preserving its mode."""
    if config.is_symlink() or config.read_bytes() != expected:
        raise t.Stop("HAPROXY_CHANGED")
    old = config.stat()
    with tempfile.NamedTemporaryFile(dir=config.parent, prefix=".unitok-", delete=False) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(body)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.fchown(tmp.fileno(), old.st_uid, old.st_gid)
            shutil.copystat(config, name)
            if config.read_bytes() != expected:
                raise t.Stop("HAPROXY_CHANGED")
            os.replace(name, config)
        finally:
            name.unlink(missing_ok=True)


def http_check(host, token):
    con = http.client.HTTPConnection("127.0.0.1", 80, timeout=2)
    try:
        con.request("GET", CHECK + token, headers={"Host": host})
        r = con.getresponse()
        return r.status == 200 and r.read(128) == token.encode()
    except (OSError, http.client.HTTPException):
        return False
    finally:
        con.close()


def verify_bridge(t, p):
    token = secrets.token_urlsafe(24)

    class Probe(http.server.BaseHTTPRequestHandler):
        timeout = 2

        def do_GET(self):
            if self.path != CHECK + token or self.headers.get("Host") != p["host"]:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(token)))
            self.end_headers()
            self.wfile.write(token.encode())

        def log_message(self, *a):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", p["challenge"]), Probe) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for i in range(12):
                if http_check(p["host"], token):
                    if http_check("unitok-" + token.lower() + ".invalid", token):
                        raise t.Stop("NGINX_DEFAULT_WOULD_CHANGE")
                    return
                time.sleep(0.4)
            raise t.Stop("NGINX_CHALLENGE_UNREACHABLE")
        finally:
            server.shutdown()
            thread.join()


def wait_certificate(t, p):
    t.stage("ISSUE_CERTIFICATE")
    ctx = ssl.create_default_context()
    for i in range(53):
        if (
            i % 5 == 0
            and t.run(
                "docker", "inspect", "--format", "{{.State.Running}}", "unitok-https", read=True
            )
            != "true"
        ):
            raise t.Stop("HTTPS_START")
        try:
            with socket.create_connection(
                ("127.0.0.1", p.get("edge", p["public"])), timeout=3
            ) as raw:
                with ctx.wrap_socket(raw, server_hostname=p["host"]):
                    return
        except OSError:
            time.sleep(2)
    raise t.Stop("CHECK_PUBLIC_PORT_80_AND_DNS")


def connect(t, previous, host, port):
    p, site, image, path, config, unit, original, patched = preflight(t, previous, host, port)
    t.stage("BACKUP")
    backup = Path(tempfile.mkdtemp(prefix="before-domain-", dir=t.BASE))
    print("UNITOK_BACKUP=" + str(backup), flush=True)
    for name in FILES:
        if not (t.BASE / name).is_file() or (t.BASE / name).is_symlink():
            raise t.Stop("MISSING_DEPLOYMENT_FILE")
        (backup / name).write_bytes((t.BASE / name).read_bytes())
    if patched is not None:
        (backup / "haproxy.cfg").write_bytes(original)
        (backup / "ingress.txt").write_text(str(config) + "\n" + unit + "\n")
        (backup / "proposed.cfg").write_bytes(patched)
        t.stage("VALIDATE_HAPROXY")
        t.run("haproxy", "-c", "-f", backup / "proposed.cfg")
    t.stage("PULL_HTTPS_IMAGE")
    if t.run("docker", "image", "inspect", t.CADDY, optional=True):
        t.run("docker", "pull", t.CADDY)
    nginx_text = site_config(p)
    new_http = new_ha = new_tls = stopped = renamed = new_api = False
    reload_http = reload_ha = False

    def abort(signum, frame):
        raise t.Stop("INTERRUPTED")

    signals = {
        signum: signal.signal(signum, abort)
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
    }
    try:
        t.stage("VALIDATE_HTTPS_CONFIG")
        t.configure(p)
        args = t.https_args()
        t.run(
            "docker",
            "run",
            "--rm",
            "--entrypoint",
            "caddy",
            *args,
            "validate",
            "--config",
            "/etc/caddy/Caddyfile",
            "--adapter",
            "caddyfile",
        )
        t.stage("VALIDATE_NGINX")
        with path.open("x") as f:
            new_http = True
            f.write(nginx_text)
        t.run("nginx", "-t")
        t.stage("RELOAD_NGINX")
        reload_http = True
        t.run("systemctl", "reload", "nginx")
        t.stage("TEST_HTTP_CHALLENGE")
        verify_bridge(t, p)
        t.stage("START_HTTPS")
        t.run(
            *t.common("unitok-https", "192m"),
            *args,
            "caddy",
            "run",
            "--config",
            "/etc/caddy/Caddyfile",
            "--adapter",
            "caddyfile",
        )
        new_tls = True
        wait_certificate(t, p)
        t.stage("SWITCH_UNITOK_ORIGIN")
        t.run("docker", "stop", "-t", "25", "unitok-api")
        stopped = True
        t.run("docker", "rename", "unitok-api", "unitok-api-prior")
        renamed = True
        t.start_api(p, image)
        new_api = True
        for i in range(30):
            if t.health(p, False) == site:
                break
            time.sleep(1)
        else:
            raise t.Stop("LOCAL_HEALTH_FAILED")
        if patched is not None:
            t.stage("ENABLE_SNI")
            if ingress(t) != (config, unit):
                raise t.Stop("HAPROXY_CHANGED")
            replace_if_same(t, config, original, patched)
            new_ha = True
            t.run("haproxy", "-c", "-f", config)
            reload_ha = True
            t.run("systemctl", "reload", unit)
        t.stage("VERIFY_HTTPS_ROUTE")
        for i in range(12):
            if t.health(p, True) == site:
                break
            time.sleep(1)
        else:
            raise t.Stop("HTTPS_ROUTE_FAILED")
        t.write(t.BASE / "status.py", Path(t.__file__).read_text())
    except BaseException:
        for signum in signals:
            signal.signal(signum, signal.SIG_IGN)
        print("UNITOK_STEP=ROLLBACK", flush=True)
        failures = []

        def attempt(*args):
            if t.run(*args, optional=True):
                failures.append(args[0])
                return False
            return True

        if new_ha:
            try:
                replace_if_same(t, config, patched, original)
                if reload_ha and attempt("haproxy", "-c", "-f", config):
                    attempt("systemctl", "reload", unit)
            except Exception:
                failures.append("HA")
        if new_http:
            try:
                if path.read_text() == nginx_text:
                    path.unlink()
                    if reload_http and attempt("nginx", "-t"):
                        attempt("systemctl", "reload", "nginx")
                else:
                    failures.append("NGINX")
            except Exception:
                failures.append("NGINX")
        if new_tls:
            t.run("docker", "logs", "--tail", "30", "unitok-https", optional=True)
            attempt("docker", "rm", "-f", "unitok-https")
        if new_api:
            attempt("docker", "rm", "-f", "unitok-api")
        for name in FILES:
            try:
                t.write(t.BASE / name, (backup / name).read_text())
            except Exception:
                failures.append("LOCAL_CONFIG")
        if renamed:
            attempt("docker", "rename", "unitok-api-prior", "unitok-api")
        if stopped:
            attempt("docker", "start", "unitok-api")
        print("UNITOK_ROLLBACK=" + ("CHECK_BACKUP" if failures else "OK"), flush=True)
        raise
    finally:
        for signum, handler in signals.items():
            signal.signal(signum, handler)
    t.run("docker", "rm", "unitok-api-prior", optional=True)
    return p
