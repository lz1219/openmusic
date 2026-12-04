#!/usr/bin/env python3
import argparse
import getpass
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent
ENV_FILE = ROOT / ".env"
ACCESS_FILE = ROOT / "access.json"
METING_TOKEN_FILE = ROOT / ".meting-bootstrap-token"
METING_INTERNAL_URL = "http://meting-api:3000"


def write_private(path, content):
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(content)
    temporary.replace(path)


def redis_command(stream, connection, *pieces):
    encoded = [piece.encode("utf-8") for piece in pieces]
    message = [b"*%d\r\n" % len(encoded)]
    message.extend(b"$%d\r\n%s\r\n" % (len(piece), piece) for piece in encoded)
    connection.sendall(b"".join(message))
    return stream.readline().rstrip(b"\r\n")


def find_empty_redis_db(password):
    with socket.create_connection(("127.0.0.1", 6379), timeout=5) as connection:
        with connection.makefile("rb") as stream:
            if redis_command(stream, connection, "AUTH", "default", password) != b"+OK":
                raise RuntimeError("Existing Redis rejected the default user credentials.")
            for index in range(15, 0, -1):
                selected = redis_command(stream, connection, "SELECT", str(index))
                if selected == b"+OK" and redis_command(stream, connection, "DBSIZE") == b":0":
                    return index
    raise RuntimeError("Redis has no empty logical database between 1 and 15.")


def prepare(password_stdin):
    if ENV_FILE.exists():
        print("Using the existing .env.")
        return

    if password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Password for the existing Redis default user: ")
    if not password:
        raise RuntimeError("Redis password is required.")
    redis_db = find_empty_redis_db(password)
    config = {
        "OPENMUSIC_IMAGE": "docker.1ms.run/w3126197382/openmusic:latest",
        "METING_IMAGE": "docker.1ms.run/w3126197382/meting-api:latest",
        "OPENMUSIC_PORT": "4000",
        "METING_PORT": "3000",
        "OPENMUSIC_BIND_ADDRESS": "0.0.0.0",
        "METING_BIND_ADDRESS": "0.0.0.0",
        "PUBLIC_HOST": "47.94.110.181",
        "ALLOW_INSECURE_COOKIES": "1",
        # node-redis treats a username-only URL as overriding a separate password.
        "REDIS_URL": "redis://host.docker.internal:6379/{}".format(redis_db),
        "REDIS_PASSWORD": password,
        "ROOM_CREDENTIAL_ENCRYPTION_KEY": secrets.token_hex(32),
        "SETUP_TOKEN": secrets.token_hex(32),
        "METING_ADMIN_PATH": "meting-" + secrets.token_hex(8),
        "METING_ADMIN_USERNAME": "meting-" + secrets.token_hex(4),
        "METING_ADMIN_PASSWORD": secrets.token_urlsafe(30),
    }
    data = ROOT / "data"
    data.mkdir(mode=0o700, exist_ok=True)
    for name, contents in (
        (".env", "CLIENT_ID_SECRET=" + secrets.token_hex(32) + "\n"),
        ("runtimeConfig.json", "{}\n"),
        ("adminConfig.json", "{}\n"),
        ("setup.lock", ""),
    ):
        target = data / name
        if not target.exists():
            write_private(target, contents)
        os.chown(target, 1000, 1000)
    downloads = data / "downloads"
    downloads.mkdir(mode=0o700, exist_ok=True)
    os.chown(downloads, 1000, 1000)
    (data / "meting").mkdir(mode=0o700, exist_ok=True)

    entries = []
    for key, value in config.items():
        escaped = value.replace("'", "\\'")
        entries.append("{}='{}'\n".format(key, escaped))
    write_private(ENV_FILE, "".join(entries))
    print("Prepared configuration using existing Redis DB {}.".format(redis_db))


def read_settings():
    settings = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if value.startswith("'") and value.endswith("'"):
            value = value[1:-1].replace("\\'", "'")
        settings[key.strip()] = value
    return settings


def request(base, path, payload=None, headers=None):
    request_headers = dict(headers or {})
    body = None
    if payload is not None:
        request_headers.update({"Content-Type": "application/json", "Origin": base})
        body = json.dumps(payload).encode("utf-8")
    try:
        with urlopen(Request(base + path, data=body, headers=request_headers), timeout=12) as response:
            return json.load(response)
    except HTTPError as error:
        raise RuntimeError("{} returned HTTP {}.".format(path, error.code)) from None


def bases(settings):
    return (
        "http://127.0.0.1:" + settings["OPENMUSIC_PORT"],
        "http://127.0.0.1:" + settings["METING_PORT"],
    )


def meting_token(settings, base):
    if METING_TOKEN_FILE.exists():
        return METING_TOKEN_FILE.read_text(encoding="utf-8").strip()

    username = settings["METING_ADMIN_USERNAME"]
    login = request(base, "/admin/login", {"username": username, "password": settings["METING_ADMIN_PASSWORD"]})
    session = (login.get("data") or {}).get("token")
    if not session or login.get("require2FA"):
        raise RuntimeError("Meting administrator login did not return a session.")
    headers = {"X-Auth-Username": username, "X-Auth-Token": session}
    try:
        result = request(base, "/admin/tokens", {"name": "OpenMusic local deployment", "permissions": []}, headers)
        token = (result.get("data") or {}).get("token")
        if not token:
            raise RuntimeError("Meting did not issue an API token.")
        write_private(METING_TOKEN_FILE, token + "\n")
    finally:
        request(base, "/admin/logout", {}, headers)
    return token


def assert_running(openmusic, meting):
    request(openmusic, "/api/health")
    status = request(openmusic, "/api/setup/status")
    if status.get("setupRequired") is not False:
        raise RuntimeError("OpenMusic initialization is pending.")
    try:
        with urlopen(meting + "/", timeout=8) as result:
            if result.status != 200:
                raise RuntimeError("Meting is unhealthy.")
    except HTTPError as error:
        raise RuntimeError("Meting health check returned HTTP {}.".format(error.code)) from None


def finish(settings):
    openmusic, meting = bases(settings)
    public_host = settings.get("PUBLIC_HOST", "").strip()
    openmusic_url = settings.get("OPENMUSIC_PUBLIC_URL") or (
        "http://{}:{}".format(public_host, settings["OPENMUSIC_PORT"]) if public_host else openmusic
    )
    meting_url = "http://{}:{}".format(public_host, settings["METING_PORT"]) if public_host else meting
    status = request(openmusic, "/api/setup/status")
    if status.get("setupRequired") is False:
        if not ACCESS_FILE.exists():
            raise RuntimeError("OpenMusic is initialized but access.json is missing.")
        assert_running(openmusic, meting)
        print("OpenMusic and Meting are ready.")
        return

    headers = {"X-Setup-Token": settings["SETUP_TOKEN"]}
    redis = {"mode": "url", "url": settings["REDIS_URL"]}
    if not request(openmusic, "/api/setup/test-redis", {"redis": redis}, headers).get("ok"):
        raise RuntimeError("OpenMusic could not reach the existing Redis.")
    token = meting_token(settings, meting)
    access = request(
        openmusic,
        "/api/setup/complete",
        {
            "siteUrl": openmusic_url,
            "redis": redis,
            "metingApiUrl": METING_INTERNAL_URL,
            "metingApiAuth": token,
            "trustProxy": False,
            "adminPath": "/manage-" + secrets.token_hex(8),
        },
        headers,
    )
    if not access.get("ok"):
        raise RuntimeError("OpenMusic initialization did not complete.")
    result = {
        "openmusic": {
            "url": openmusic_url,
            "admin_url": openmusic_url + access["adminPath"],
            "username": access["username"],
            "password": access["password"],
        },
        "meting": {
            "admin_url": meting_url + "/" + settings["METING_ADMIN_PATH"],
            "username": settings["METING_ADMIN_USERNAME"],
            "password": settings["METING_ADMIN_PASSWORD"],
        },
    }
    write_private(ACCESS_FILE, json.dumps(result, indent=2) + "\n")
    if METING_TOKEN_FILE.exists():
        METING_TOKEN_FILE.unlink()
    time.sleep(4)
    for attempt in range(15):
        try:
            assert_running(openmusic, meting)
            print("OpenMusic and Meting are ready. Credentials saved in access.json (mode 0600).")
            return
        except (OSError, URLError, RuntimeError):
            if attempt == 14:
                raise
            time.sleep(2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("prepare", "finish", "status"))
    parser.add_argument("--redis-password-stdin", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "prepare":
        prepare(args.redis_password_stdin)
    elif args.action == "finish":
        finish(read_settings())
    else:
        assert_running(*bases(read_settings()))
        print("OpenMusic and Meting respond. OpenMusic is initialized.")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, URLError, ValueError) as error:
        print("OpenMusic deployment check failed: {}".format(error), file=sys.stderr)
        sys.exit(1)
