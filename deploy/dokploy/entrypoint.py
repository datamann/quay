"""Generate the testing configuration from Dokploy's environment, then start Quay."""

import base64
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote, urlsplit


def scanner_config(env):
    """Read opt-in Clair settings without exposing credentials in validation errors."""
    config = {}
    for name in ("FEATURE_SECURITY_SCANNER", "FEATURE_SECURITY_NOTIFICATIONS"):
        value = env.get(name, "false")
        if value not in ("true", "false"):
            raise ValueError(f"{name} must be true or false")
        config[name] = value == "true"
    if not config["FEATURE_SECURITY_SCANNER"]:
        if config["FEATURE_SECURITY_NOTIFICATIONS"]:
            raise ValueError("Security notifications require security scanning")
        return config

    endpoint = env.get("SECURITY_SCANNER_V4_ENDPOINT", "")
    try:
        parsed = urlsplit(endpoint)
        valid_endpoint = (
            parsed.scheme in ("http", "https")
            and parsed.hostname
            and (parsed.port is None or parsed.port > 0)
            and parsed.username is None
            and parsed.password is None
            and parsed.path in ("", "/")
            and not parsed.query
            and not parsed.fragment
            and not any(character.isspace() for character in endpoint)
        )
    except ValueError:
        valid_endpoint = False
    if not valid_endpoint:
        raise ValueError("SECURITY_SCANNER_V4_ENDPOINT must be an HTTP(S) API base URL")
    psk = env.get("SECURITY_SCANNER_V4_PSK", "")
    try:
        decoded = base64.b64decode(psk, validate=True)
    except ValueError:
        raise ValueError("SECURITY_SCANNER_V4_PSK must be base64 encoded") from None
    if len(decoded) < 16:
        raise ValueError("SECURITY_SCANNER_V4_PSK must encode at least 16 random bytes")
    config.update(SECURITY_SCANNER_V4_ENDPOINT=endpoint, SECURITY_SCANNER_V4_PSK=psk)
    return config


def build_config(env):
    """Validate deployment inputs and construct a Quay configuration."""
    required = (
        "QUAY_HOSTNAME",
        "QUAY_ADMIN_USER",
        "QUAY_SECRET_KEY",
        "QUAY_DATABASE_SECRET_KEY",
        "QUAY_DB_PASSWORD",
    )
    for name in required:
        if not env.get(name):
            raise ValueError(f"{name} must be set")

    hostname = env["QUAY_HOSTNAME"]
    if len(hostname) > 253 or not all(
        re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
        for label in hostname.split(".")
    ):
        raise ValueError("QUAY_HOSTNAME must be a DNS hostname without a scheme, port or path")
    username = env["QUAY_ADMIN_USER"]
    if not 2 <= len(username) <= 255 or not re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", username):
        raise ValueError("QUAY_ADMIN_USER must be a lowercase Quay username")
    for name in ("QUAY_SECRET_KEY", "QUAY_DATABASE_SECRET_KEY", "QUAY_DB_PASSWORD"):
        if len(env[name]) < 32:
            raise ValueError(f"{name} must contain at least 32 characters")
    initialize = env.get("QUAY_USER_INITIALIZE", "false")
    if initialize not in ("true", "false"):
        raise ValueError("QUAY_USER_INITIALIZE must be true or false")

    redis = {"host": "quay-redis", "port": 6379}
    return {
        "AUTHENTICATION_TYPE": "Database",
        "SERVER_HOSTNAME": hostname,
        "PREFERRED_URL_SCHEME": "https",
        "EXTERNAL_TLS_TERMINATION": True,
        "SETUP_COMPLETE": True,
        "SECRET_KEY": env["QUAY_SECRET_KEY"],
        "DATABASE_SECRET_KEY": env["QUAY_DATABASE_SECRET_KEY"],
        "DB_URI": f"postgresql://quay:{quote(env['QUAY_DB_PASSWORD'], safe='')}@quay-db:5432/quay",
        "BUILDLOGS_REDIS": redis.copy(),
        "USER_EVENTS_REDIS": redis.copy(),
        "DISTRIBUTED_STORAGE_CONFIG": {
            "default": ["LocalStorage", {"storage_path": "/datastorage/registry"}]
        },
        "DISTRIBUTED_STORAGE_DEFAULT_LOCATIONS": [],
        "DISTRIBUTED_STORAGE_PREFERENCE": ["default"],
        "USERFILES_LOCATION": "default",
        "USERFILES_PATH": "userfiles/",
        "LOG_ARCHIVE_LOCATION": "default",
        "SUPER_USERS": [env["QUAY_ADMIN_USER"]],
        "FEATURE_SUPER_USERS": True,
        "FEATURE_DIRECT_LOGIN": True,
        "FEATURE_USER_CREATION": False,
        "FEATURE_USER_INITIALIZE": initialize == "true",
        "FEATURE_ANONYMOUS_ACCESS": False,
        "FEATURE_MAILING": False,
        "FEATURE_BUILD_SUPPORT": False,
        "FEATURE_REPO_MIRROR": False,
        **scanner_config(env),
        "FEATURE_STORAGE_REPLICATION": False,
        "FEATURE_UI_V2": True,
        "DEFAULT_TAG_EXPIRATION": "2w",
        "TAG_EXPIRATION_OPTIONS": ["0s", "1d", "1w", "2w", "4w"],
    }


def write_config(config, directory):
    """Atomically persist config and refuse accidental encryption-key changes."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / "config.yaml"
    if destination.exists():
        # This volume is owned by this entrypoint; JSON is also valid YAML.
        previous = json.loads(destination.read_text(encoding="utf-8"))
        if previous.get("DATABASE_SECRET_KEY") != config["DATABASE_SECRET_KEY"]:
            raise ValueError("QUAY_DATABASE_SECRET_KEY differs from the persisted configuration")
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(config, stream, indent=2)
            stream.write("\n")
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main():
    """Prepare writable storage and pass control to the upstream entrypoint."""
    try:
        config = build_config(os.environ)
        write_config(config, Path(os.environ.get("QUAYCONF", "/quay-registry/conf")) / "stack")
        Path("/datastorage/registry").mkdir(parents=True, exist_ok=True)
    except (ValueError, OSError):
        # Avoid logging file contents, URIs or environment values containing secrets.
        print(
            "Dokploy configuration failed; check required inputs and persisted key.",
            file=sys.stderr,
        )
        return 1
    entrypoint = "/quay-registry/quay-entrypoint.sh"
    os.execv(entrypoint, [entrypoint, *(sys.argv[1:] or ["registry"])])


if __name__ == "__main__":
    sys.exit(main())
