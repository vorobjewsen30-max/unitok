"""Unitok single-node deployment. Public stdout, private root-only diagnostic log."""

import argparse
import contextlib
import fcntl
import hashlib
import http.client
import ipaddress
import json
import os
import platform
import re
import secrets
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE = Path("/var/lib/unitok")
SRC = Path(__file__).resolve().parents[1]
CADDY = (
    "caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0"
)
TAG = "app.unitok.deployment"
LOG = None
step = "PREFLIGHT"


def stage(s):
    global step
    step = s
    print("UNITOK_STEP=" + s, flush=True)


class Stop(Exception):
    pass


def run(*a, read=False, optional=False):
    p = subprocess.run(
        [str(s) for s in a],
        stdout=subprocess.PIPE if read else LOG,
        stderr=LOG,
        env={**os.environ, "DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "l"},
        cwd=SRC,
        text=True,
    )
    if p.returncode and not optional:
        raise Stop(step)
    return (p.stdout or "").strip() if read else p.returncode


def free(port):
    for family, addr in [(socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")]:
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind((addr, port))
                s.listen(1)
        except OSError as e:
            if family == socket.AF_INET6 and e.errno in (97, 99):
                continue
            return False
    return True


def choose_port(avoid=()):
    for p in (18443, 19443, 20443, 21443, 22443, 23443, 24443, 25443, *range(26000, 26800)):
        if p not in avoid and free(p):
            return p
    raise Stop("NO_FREE_PORT")


def valid(host):
    try:
        addr = ipaddress.ip_address(host)
        if addr.version != 4 or not addr.is_global or addr.is_multicast:
            raise Stop("NEED_PUBLIC_IPV4")
    except ValueError:
        if len(host) > 250 or not re.fullmatch(
            r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host
        ):
            raise Stop("BAD_HOST")
    return host


def detect_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 443))
            addr = s.getsockname()[0]
        if ipaddress.IPv4Address(addr).is_global:
            return addr
    except OSError:
        pass
    try:
        with urllib.request.urlopen("https://api.ipify.org", timeout=8) as r:
            return valid(str(ipaddress.IPv4Address(r.read(64).decode().strip())))
    except Exception:
        raise Stop("NEED_PUBLIC_IPV4")


def plan(host, port=0, proxy=False, inner=0):
    host = valid(host)
    p80, p443 = free(80), free(443)
    if proxy:
        public = port or 443
        method = "proxy"
    else:
        if port and (port < 1024 and port != 443 or port > 65535):
            raise Stop("BAD_PORT")
        public = port or (6767 if free(6767) else choose_port([inner]))
        if not free(public):
            raise Stop("PORT_IN_USE")
        if p80:
            method = "http"
        elif p443:
            method = "alpn"
        else:
            method = "waiting"
    origin = "https://" + host + (":" + str(public) if public != 443 else "")
    return dict(
        host=host, origin=origin, public=public, method=method, inner=inner or choose_port([public])
    )


def caddyfile(p):
    host = p["host"]
    profile = "profile shortlived" if host[-1].isdigit() else ""
    disable = "disable_http_challenge" if p["method"] == "alpn" else "disable_tlsalpn_challenge"
    local = ""
    site = p["origin"]
    options = "default_sni " + host
    if p["method"] == "sni":
        # The public origin is :443. Only HAProxy reaches the private TLS socket.
        site = "https://%s:%d {\n    bind 127.0.0.1" % (host, p["edge"])
        options = """servers 127.0.0.1:%d {
        listener_wrappers {
            proxy_protocol {
                allow 127.0.0.1/32
                fallback_policy reject
                timeout 5s
            }
            tls
        }
        protocols h1 h2
        strict_sni_host on
        timeouts {
            read_header 12s
            read_body 300s
            idle 90s
        }
        max_header_size 32KB
    }""" % p["edge"]
    else:
        site += " {"
    if p["method"] in ("sni", "domain-port"):
        challenge = int(p["challenge"])
        disable += "\n            alt_http_port %d" % challenge
        # Caddy handles HTTP-01 before the fallback handler. Keep this socket
        # on loopback permanently, including between certificate renewals.
        local = (
            """
http://:%d {
    bind 127.0.0.1
    respond "Unitok ACME" 404
}
"""
            % challenge
        )
    return (
        """{
    admin off
    auto_https disable_redirects
    %s
    servers {
        protocols h1 h2
        timeouts {
            read_header 12s
            read_body 300s
            idle 90s
        }
        max_header_size 32KB
    }
}
%s
    tls {
        issuer acme {
            %s
            %s
        }
    }
    request_body {
        max_size 85MB
    }
    reverse_proxy 127.0.0.1:%s {
        header_up X-Forwarded-For {remote_host}
    }
}
"""
        % (options, site, disable, profile, p["inner"])
        + local
    )


def write(path, body, uid=0):
    tmp = path.with_suffix(".writing")
    tmp.write_text(body)
    os.chmod(tmp, 0o600)
    os.chown(tmp, uid, uid)
    os.replace(tmp, path)


def configure(p):
    if not (BASE / "owner.secret").exists():
        if (BASE / "state" / "unitok.sqlite").exists():
            raise Stop("OWNER_SECRET_MISSING")
        write(BASE / "owner.secret", secrets.token_urlsafe(36))
    code = (BASE / "owner.secret").read_text().strip()
    if not re.fullmatch("[a-zA-Z0-9_-]{48}", code):
        raise Stop("INVALID_SECRET_FILE")
    env = BASE / "settings.env"
    if not env.exists():
        write(
            env,
            "UNITOK_SAMPLES=1\nUNITOK_BUDGET_MB=10240\nUNITOK_SMS_DAY=30\nTWILIO_ACCOUNT_SID=\nTWILIO_AUTH_TOKEN=\nTWILIO_VERIFY_SERVICE_SID=\n",
        )
    write(
        BASE / "runtime.env",
        "UNITOK_ORIGIN="
        + p["origin"]
        + "\nUNITOK_INVITE_HASH="
        + hashlib.sha256(code.encode()).hexdigest()
        + "\n",
    )
    write(BASE / "owner-link.txt", p["origin"] + "/#invite=" + code + "\n")
    write(BASE / "Caddyfile", caddyfile(p))
    write(BASE / "plan.json", json.dumps(p))
    write(
        BASE / "proxy-example.txt",
        """# Optional existing HTTPS reverse proxy. Adapt to your domain.
%s {
    reverse_proxy 127.0.0.1:%d {
        header_up X-Forwarded-For {remote_host}
    }
}
# Nginx, inside the HTTPS server{} block
location / {
    client_max_body_size 85m;
    proxy_pass http://127.0.0.1:%d;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_read_timeout 320s;
}
"""
        % (p["origin"], p["inner"], p["inner"]),
    )


def apt_available(name):
    """Some releases bundle the client in docker.io, others split it out."""
    data = run("apt-cache", "show", "--no-all-versions", name, read=True, optional=True)
    return "Package: " + name in data.splitlines()


def install_docker():
    if not (shutil.which("apt-get") and shutil.which("apt-cache")):
        raise Stop("NEED_DOCKER_CLI")
    stage("UPDATE_DOCKER_PACKAGES")
    run("apt-get", "-qq", "update")
    split = apt_available("docker-cli")
    daemon = bool(shutil.which("dockerd") or Path("/usr/sbin/dockerd").is_file())
    packages = []
    if not daemon or not split:
        packages.append("docker.io")
    if split:
        packages.append("docker-cli")
    if apt_available("docker-buildx"):
        packages.append("docker-buildx")
    packages.append("ca-certificates")
    stage("INSTALL_DOCKER_CLI" if daemon and split else "INSTALL_DOCKER")
    run("apt-get", "-qy", "--no-remove", "--no-install-recommends", "install", *packages)
    if not shutil.which("docker"):
        raise Stop("DOCKER_CLI_MISSING")
    if not daemon:
        stage("ENABLE_DOCKER_SERVICE")
        run("systemctl", "enable", "--now", "docker.service")


def docker():
    if os.environ.get("DOCKER_HOST") and not os.environ["DOCKER_HOST"].startswith("unix://"):
        raise Stop("LOCAL_DOCKER_REQUIRED")
    if not shutil.which("docker"):
        install_docker()
    stage("CHECK_DOCKER_CLI")
    run("docker", "--version")
    stage("CHECK_DOCKER_CONTEXT")
    try:
        address = json.loads(run("docker", "context", "inspect", read=True))[0]["Endpoints"][
            "docker"
        ]["Host"]
    except (ValueError, KeyError, TypeError, IndexError):
        raise Stop("DOCKER_CONTEXT_INVALID")
    if not isinstance(address, str) or not address.startswith("unix://"):
        raise Stop("LOCAL_DOCKER_REQUIRED")
    stage("CHECK_DOCKER_ENGINE")
    probe = ("docker", "info", "--format", "{{.ServerVersion}}")
    if run(*probe, optional=True) == 0:
        return
    if address not in ("unix:///var/run/docker.sock", "unix:///run/docker.sock"):
        raise Stop("DOCKER_SOCKET_UNAVAILABLE")
    if not shutil.which("systemctl"):
        raise Stop("DOCKER_ENGINE_UNAVAILABLE")
    if run("systemctl", "is-active", "--quiet", "docker.service", optional=True):
        stage("START_DOCKER_SERVICE")
        run("systemctl", "start", "docker.service")
    for _ in range(8):
        time.sleep(1)
        if run(*probe, optional=True) == 0:
            return
    raise Stop("DOCKER_ENGINE_UNAVAILABLE")


def existing(name):
    label = run(
        "docker",
        "inspect",
        "--type",
        "container",
        "--format",
        '{{index .Config.Labels "' + TAG + '"}}',
        name,
        read=True,
        optional=True,
    )
    if label and label != "v1":
        raise Stop("NAME_CONFLICT")
    return bool(label)


def health(p, secure):
    host = p["host"]
    if secure:
        con = http.client.HTTPSConnection(
            host, p["public"], timeout=5, context=ssl.create_default_context()
        )
        # Test local TLS with the real hostname and trust chain, even if the VDS lacks hairpin NAT.
        con._create_connection = lambda addr, *args, **kw: socket.create_connection(
            ("127.0.0.1", p["public"]), timeout=4
        )
    else:
        con = http.client.HTTPConnection("127.0.0.1", p["inner"], timeout=4)
    try:
        con.request("GET", "/health", headers={"Host": p["origin"][8:]})
        r = con.getresponse()
        obj = json.loads(r.read(2048))
        if (
            r.status == 200
            and obj.get("app") == "unitok"
            and obj.get("status") == "ready"
            and obj.get("origin") == p["origin"]
            and re.fullmatch("[0-9a-f]{32}", obj["site"])
        ):
            return obj["site"]
    except Exception:
        pass
    finally:
        con.close()
    return None


def common(name, mem):
    return [
        "docker",
        "run",
        "-d",
        "--name",
        name,
        "--restart",
        "unless-stopped",
        "--label",
        TAG + "=v1",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--read-only",
        "--pids-limit",
        "112",
        "--memory",
        mem,
        "--log-opt",
        "max-size=8m",
        "--log-opt",
        "max-file=2",
        "--init",
    ]


def start_api(p, image):
    run(
        *common("unitok-api", "768m"),
        "--network",
        "host",
        "--env-file",
        str(BASE / "settings.env"),
        "--env-file",
        str(BASE / "runtime.env"),
        "--tmpfs",
        "/tmp:rw,noexec,size=275m,mode=1777",
        "-v",
        str(BASE / "jobs") + ":/jobs",
        "-v",
        str(BASE / "state") + ":/state",
        image,
        "python",
        "-m",
        "uvicorn",
        "server.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(p["inner"]),
        "--proxy-headers",
        "--forwarded-allow-ips",
        "127.0.0.1",
        "--no-access-log",
        "--limit-concurrency",
        "90",
        "--timeout-keep-alive",
        "10",
    )


def https_args():
    return [
        "--network",
        "host",
        "--user",
        "0:0",
        "--cap-add",
        "NET_BIND_SERVICE",
        "--tmpfs",
        "/config:rw,mode=1777,size=8m",
        "-v",
        str(BASE / "Caddyfile") + ":/etc/caddy/Caddyfile:ro",
        "-v",
        str(BASE / "certificates") + ":/data",
        CADDY,
    ]


def start_worker(image):
    jobmount = str(BASE / "jobs") + ":/jobs"
    run(
        *common("unitok-worker", "1024m"),
        "--network",
        "none",
        "--cpus",
        "1.0" if (os.cpu_count() or 1) == 1 else "1.4",
        "--tmpfs",
        "/tmp:rw,noexec,size=96m",
        "-v",
        jobmount,
        image,
    )


def upgrade_app(p):
    """Update an existing healthy site without changing its ingress, ports or settings."""
    stage("CHECK_EXISTING_APP")
    if not p or p.get("method") not in ("sni", "domain-port", "http", "alpn", "proxy"):
        raise Stop("NEED_INSTALLED_SITE")
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        raise Stop("LOCAL_DEFAULT_DOCKER_REQUIRED")
    # Explicit local socket only. Never install packages or start the Docker daemon here.
    os.environ["DOCKER_HOST"] = "unix:///var/run/docker.sock"
    run("docker", "info", "--format", "{{.ServerVersion}}")
    names = ("unitok-api", "unitok-worker")
    for name in names:
        if not existing(name):
            raise Stop("MISSING_UNITOK_CONTAINER")
        if container_id(name + "-prior"):
            raise Stop("UNFINISHED_UPDATE")
    for file in ("runtime.env", "settings.env", "state/unitok.sqlite"):
        if not (BASE / file).is_file() or (BASE / file).is_symlink():
            raise Stop("CHECK_APP_DATA")
    for folder in ("jobs", "state"):
        if not (BASE / folder).is_dir() or (BASE / folder).is_symlink():
            raise Stop("CHECK_APP_DATA")
    database = BASE / "state" / "unitok.sqlite"
    if shutil.disk_usage(BASE).free < 1600 * 1024**2 + 2 * database.stat().st_size:
        raise Stop("NEED_DISK_FOR_BACKUP")
    site = health(p, False)
    if not site or health(p, True) != site:
        raise Stop("EXISTING_SITE_NOT_READY")

    prefix = "unitok-local"
    for target in ("media", "app"):
        stage("BUILD_" + target.upper() + "_IMAGE")
        run("docker", "build", "--target", target, "-t", prefix + ":" + target, ".")

    # Move the known containers aside before creating either replacement.
    # Record the IDs so that rollback never removes an unrelated container.
    previous = {}
    replacements = {}
    stopped = []
    moved = []
    for name in names:
        previous[name] = container_id(name)
        if not previous[name] or not existing(name) or container_id(name + "-prior"):
            raise Stop("CONTAINER_CHANGED")

    import signal

    def abort(signum, frame):
        raise Stop("INTERRUPTED")

    signals = {
        signum: signal.signal(signum, abort)
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
    }
    try:
        stage("PAUSE_APP")
        for name in names:
            stopped.append(name)
            run("docker", "stop", "-t", "45", previous[name])
            run("docker", "rename", previous[name], name + "-prior")
            moved.append(name)
        if not free(p["inner"]):
            raise Stop("PORT_CONFLICT")
        stage("BACKUP_DATABASE")
        backup = BASE / ("before-app-" + secrets.token_hex(8) + ".sqlite")
        # Both writers have stopped. Work on a private copy, including uncheckpointed WAL,
        # so sqlite never creates root-owned WAL or SHM files in the live data directory.
        for suffix in ("", "-wal", "-journal"):
            src = Path(str(database) + suffix)
            if src.is_symlink() or (src.exists() and not src.is_file()):
                raise Stop("CHECK_APP_DATA")
            if src.exists():
                shutil.copyfile(src, Path(str(backup) + suffix))
        with contextlib.closing(sqlite3.connect(str(backup))) as dst:
            if dst.execute("SELECT v FROM meta WHERE k='site'").fetchone() != (site,):
                raise Stop("SITE_MISMATCH")
            dst.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise Stop("DATABASE_CHECK_FAILED")
        print("UNITOK_BACKUP=" + str(backup), flush=True)
        heartbeat = BASE / "jobs" / "health"
        before = heartbeat.stat().st_mtime_ns if heartbeat.is_file() else 0
        for name, image in (("unitok-worker", "media"), ("unitok-api", "app")):
            stage("START_" + name[7:].upper())
            if container_id(name):
                raise Stop("NAME_CONFLICT")
            try:
                if image == "media":
                    start_worker(prefix + ":media")
                else:
                    start_api(p, prefix + ":app")
            finally:
                # A failed docker run may leave a created but stopped container.
                current = container_id(name)
                if current and current != previous[name] and existing(name):
                    replacements[name] = current
            if name not in replacements:
                raise Stop("START_FAILED")
        stage("VERIFY_APP")
        for _ in range(40):
            if (
                heartbeat.is_file()
                and heartbeat.stat().st_mtime_ns != before
                and health(p, False) == site
                and health(p, True) == site
            ):
                break
            time.sleep(1)
        else:
            raise Stop("APP_HEALTH_FAILED")
    except BaseException as exc:
        # The 1.1 migration only adds fields and a table. Retain all new user data.
        with contextlib.suppress(OSError):
            print("UNITOK_STEP=ROLLBACK_APP", flush=True)
        errors = []
        for cid in reversed(list(replacements.values())):
            errors.append(run("docker", "rm", "-f", cid, optional=True))
        for name in reversed(stopped):
            if name in moved:
                errors.append(run("docker", "rename", previous[name], name, optional=True))
            errors.append(run("docker", "start", previous[name], optional=True))
        if any(errors):
            raise Stop("CHECK_APP_ROLLBACK") from exc
        raise
    finally:
        for signum, previous_handler in signals.items():
            signal.signal(signum, previous_handler)
    for cid in previous.values():
        if run("docker", "rm", cid, optional=True):
            print("UNITOK_WARNING=PRIOR_CONTAINER_RETAINED")
    print("UNITOK_APP=1.1.0")
    status(p, 5)


def container_id(name):
    value = run(
        "docker",
        "inspect",
        "--type",
        "container",
        "--format",
        "{{.Id}}",
        name,
        read=True,
        optional=True,
    )
    if value and not re.fullmatch("[0-9a-f]{64}", value):
        raise Stop("UNEXPECTED_CONTAINER_ID")
    return value


def deploy(p):
    stage("CHECK_STORAGE")
    if shutil.disk_usage(BASE).free < 1600 * 1024 * 1024:
        raise Stop("DISK_LT_1600MB")
    docker()
    for name in ("unitok-api", "unitok-worker", "unitok-https"):
        existing(name)
        if existing(name + "-prior"):
            raise Stop("UNFINISHED_UPDATE")
    prefix = "unitok-local"
    for name in ("media", "app"):
        stage("BUILD_" + name.upper() + "_IMAGE")
        run("docker", "build", "--target", name, "-t", prefix + ":" + name, ".")
    standalone = p["method"] not in ("waiting", "proxy")
    if standalone:
        stage("PULL_HTTPS_IMAGE")
        if run("docker", "image", "inspect", CADDY, optional=True):
            run("docker", "pull", CADDY)
    for folder, uid in [("jobs", 10010), ("state", 10010), ("certificates", 0)]:
        path = BASE / folder
        path.mkdir(mode=0o700, exist_ok=True)
        if path.is_symlink():
            raise Stop("UNSAFE_PATH")
        os.chown(path, uid, uid)
    stage("PREPARE_CONFIG")
    backup = {
        f: (BASE / f).read_bytes()
        for f in ("Caddyfile", "plan.json", "runtime.env", "owner-link.txt", "proxy-example.txt")
        if (BASE / f).exists()
    }
    configure(p)
    caddy_args = https_args()
    started = []
    old = []
    try:
        if standalone:
            stage("VALIDATE_HTTPS_CONFIG")
            run(
                "docker",
                "run",
                "--rm",
                "--entrypoint",
                "caddy",
                *caddy_args,
                "validate",
                "--config",
                "/etc/caddy/Caddyfile",
                "--adapter",
                "caddyfile",
            )
        stage("START_SERVICES")
        for name in ("unitok-https", "unitok-api", "unitok-worker"):
            if existing(name):
                run("docker", "stop", "-t", "25", name)
                run("docker", "rename", name, name + "-prior")
                old.append(name)
        if not free(p["inner"]) or (
            standalone
            and (
                not free(p.get("edge", p["public"]))
                or ("challenge" in p and not free(p["challenge"]))
                or (p["method"] == "http" and not free(80))
                or (p["method"] == "alpn" and not free(443))
            )
        ):
            raise Stop("PORT_CONFLICT")
        if (BASE / "state" / "unitok.sqlite").is_file():
            with (
                contextlib.closing(sqlite3.connect(str(BASE / "state" / "unitok.sqlite"))) as src,
                contextlib.closing(sqlite3.connect(str(BASE / "previous.sqlite"))) as dst,
            ):
                src.backup(dst)
        stage("START_WORKER")
        start_worker(prefix + ":media")
        started.append("unitok-worker")
        stage("START_API")
        start_api(p, prefix + ":app")
        started.append("unitok-api")
        stage("LOCAL_HEALTH")
        for _ in range(50):
            if health(p, False):
                break
            time.sleep(1)
        else:
            raise Stop("LOCAL_HEALTH_FAILED")
        if standalone:
            stage("START_HTTPS")
            run(
                *common("unitok-https", "192m"),
                *caddy_args,
                "caddy",
                "run",
                "--config",
                "/etc/caddy/Caddyfile",
                "--adapter",
                "caddyfile",
            )
            started.append("unitok-https")
            time.sleep(2)
            if (
                run(
                    "docker", "inspect", "--format", "{{.State.Running}}", "unitok-https", read=True
                )
                != "true"
            ):
                raise Stop("HTTPS_START")
    except BaseException:
        for name in reversed(started):
            run("docker", "logs", "--tail", "18", name, optional=True)
            run("docker", "rm", "-f", name, optional=True)
        for f, body in backup.items():
            write(BASE / f, body.decode())
        for name in reversed(old):
            run("docker", "rename", name + "-prior", name, optional=True)
            run("docker", "start", name, optional=True)
        raise
    for name in old:
        run("docker", "rm", name + "-prior", optional=True)
    write(BASE / "status.py", Path(__file__).read_text())


def status(p, wait):
    print("UNITOK_URL=" + p["origin"])
    print("UNITOK_PORT=" + str(p["public"]))
    print("UNITOK_LOCAL_PORT=" + str(p["inner"]))
    print("UNITOK_TLS=" + p["method"])
    site = health(p, False)
    if not site:
        raise Stop("LOCAL_HEALTH_FAILED")
    print("UNITOK_SITE=" + site, flush=True)
    if p["method"] == "waiting":
        raise Stop("NEED_PROXY_80_443_BUSY")
    if p["method"] == "proxy":
        print("UNITOK_STATUS=VERIFY_EXTERNAL_PROXY")
        return
    stage("TLS_CHECK")
    for i in range(wait):
        if health(p, True) == site:
            print("UNITOK_STATUS=READY")
            return
        if wait > 1:
            time.sleep(2)
    raise Stop("TLS_PENDING")


def main():
    global LOG
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", help="DNS name or public IPv4")
    ap.add_argument("--port", default=0, type=int)
    ap.add_argument(
        "--proxy", action="store_true", help="TLS is terminated by an existing reverse proxy"
    )
    ap.add_argument("--app-only", action="store_true", help="Update the API and worker on a running site")
    ap.add_argument("--status", action="store_true")
    ap.add_argument(
        "--connect",
        metavar="DOMAIN",
        help="Connect an installed site through nginx and an existing HAProxy SNI frontend",
    )
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.app_only and (a.host or a.port or a.proxy or a.connect or a.status or a.dry_run):
        raise Stop("APP_ONLY_TAKES_NO_OPTIONS")
    if not 0 <= a.port <= 65535:
        raise Stop("BAD_PORT")
    if a.dry_run and a.connect:
        raise Stop("DRY_RUN_NOT_SUPPORTED_FOR_CONNECT")
    if a.dry_run:
        p = plan(a.host or "unitok.example.org", a.port, a.proxy)
        print(json.dumps(p))
        print(caddyfile(p))
        return
    if os.geteuid() != 0:
        raise Stop("NEED_ROOT")
    if sys.version_info < (3, 8):
        raise Stop("NEED_PYTHON38")
    if platform.machine() not in ("amd64", "x86_64", "aarch64", "arm64"):
        raise Stop("CPU_UNSUPPORTED")
    os.umask(0o077)
    if (
        BASE.is_symlink()
        or BASE.exists()
        and (BASE.stat().st_uid != 0 or BASE.stat().st_mode & 0o077)
    ):
        raise Stop("CHECK_PRIVATE_DIRECTORY")
    BASE.mkdir(mode=0o700, exist_ok=True)
    lock = (BASE / "lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise Stop("ALREADY_RUNNING")
    LOG = (BASE / "install.log").open("a")
    previous = (
        json.loads((BASE / "plan.json").read_text()) if (BASE / "plan.json").exists() else None
    )
    if a.status or Path(__file__).name == "status.py":
        if not previous:
            raise Stop("NOT_INSTALLED")
        return status(previous, 1)
    if a.app_only:
        return upgrade_app(previous)
    if a.connect:
        if a.host or a.proxy or a.dry_run or not previous:
            raise Stop("NEED_INSTALLED_SITE")
        host = valid(a.connect.lower())
        if host[-1].isdigit() or (a.port and a.port < 1024):
            raise Stop("BAD_DOMAIN_OR_PORT")
        if previous["method"] in ("sni", "domain-port") and previous["host"] == host:
            return status(previous, 5)
        if previous["method"] != "waiting":
            raise Stop("NOT_WAITING")
        import importlib.util

        spec = importlib.util.spec_from_file_location("unitok_domain", SRC / "deploy" / "domain.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        connected = module.connect(sys.modules[__name__], previous, host, a.port)
        return status(connected, 5)
    if previous and not (a.host or a.port or a.proxy) and previous["method"] != "waiting":
        p = previous
    else:
        if a.proxy and not a.host:
            raise Stop("NEED_PROXY_HOST")
        p = plan(a.host or detect_ip(), a.port, a.proxy, previous["inner"] if previous else 0)
    deploy(p)
    status(p, 50)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        if LOG:
            import traceback

            traceback.print_exc(file=LOG)
        print("UNITOK_STATUS=" + (str(exc) if isinstance(exc, Stop) else "ERROR_" + step))
        sys.exit(1)
