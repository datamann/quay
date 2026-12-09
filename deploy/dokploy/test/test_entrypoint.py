"""Standalone deployment tests: python -m unittest discover -s deploy/dokploy/test -v."""

import base64
import importlib.util
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote, urlsplit

MODULE_PATH = Path(__file__).resolve().parents[1] / "entrypoint.py"
SPEC = importlib.util.spec_from_file_location("dokploy_entrypoint", MODULE_PATH)
entrypoint = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(entrypoint)


class DeploymentConfigTest(unittest.TestCase):
    def setUp(self):
        self.env = {
            "QUAY_HOSTNAME": "registry.example.com",
            "QUAY_ADMIN_USER": "quayadmin",
            "QUAY_SECRET_KEY": "QUAY_FIXTURE_ONLY-session-key-00000000",
            "QUAY_DATABASE_SECRET_KEY": "QUAY_FIXTURE_ONLY-database-key-0000000",
            "QUAY_DB_PASSWORD": "QUAY_FIXTURE_ONLY-db-password-@:/%$#'\"",
        }

    def test_database_password_round_trip(self):
        config = entrypoint.build_config(self.env)
        uri = urlsplit(config["DB_URI"])
        self.assertEqual(uri.hostname, "quay-db")
        self.assertEqual(unquote(uri.password), self.env["QUAY_DB_PASSWORD"])

    def clair_env(self):
        return {
            **self.env,
            "FEATURE_SECURITY_SCANNER": "true",
            "SECURITY_SCANNER_V4_ENDPOINT": "http://clair:6060",
            "SECURITY_SCANNER_V4_PSK": base64.b64encode(
                b"QUAY_FIXTURE_ONLY-clair-shared-key"
            ).decode("ascii"),
        }

    def test_scanner_disabled_by_default(self):
        config = entrypoint.build_config(self.env)
        self.assertFalse(config["FEATURE_SECURITY_SCANNER"])
        self.assertFalse(config["FEATURE_SECURITY_NOTIFICATIONS"])
        self.assertNotIn("SECURITY_SCANNER_V4_ENDPOINT", config)
        self.assertNotIn("SECURITY_SCANNER_V4_PSK", config)

    def test_clair_settings_survive_config_generation_and_redeploy(self):
        env = self.clair_env()
        env["FEATURE_SECURITY_NOTIFICATIONS"] = "true"
        with tempfile.TemporaryDirectory() as directory:
            # Reproduce updating the originally scanner-disabled deployment.
            entrypoint.write_config(entrypoint.build_config(self.env), directory)
            for _ in range(2):
                entrypoint.write_config(entrypoint.build_config(env), directory)
                stored = json.loads((Path(directory) / "config.yaml").read_text())
                self.assertTrue(stored["FEATURE_SECURITY_SCANNER"])
                self.assertTrue(stored["FEATURE_SECURITY_NOTIFICATIONS"])
                self.assertEqual(
                    stored["SECURITY_SCANNER_V4_ENDPOINT"], env["SECURITY_SCANNER_V4_ENDPOINT"]
                )
                self.assertEqual(stored["SECURITY_SCANNER_V4_PSK"], env["SECURITY_SCANNER_V4_PSK"])
                self.assertEqual(
                    stored["DATABASE_SECRET_KEY"], self.env["QUAY_DATABASE_SECRET_KEY"]
                )

    def test_enabled_scanner_rejects_missing_or_invalid_connection_settings(self):
        invalid = {
            "SECURITY_SCANNER_V4_ENDPOINT": [
                "",
                "clair:6060",
                "ftp://clair",
                "http://clair:bad",
                "http://clair:0",
                "http://user:password@clair",
                "http://clair/api",
                "http://clair?x=1",
                "http://clair/#fragment",
                "http://clair host",
            ],
            "SECURITY_SCANNER_V4_PSK": [
                "",
                "not-base64!",
                base64.b64encode(b"short").decode("ascii"),
            ],
        }
        for name, values in invalid.items():
            for value in values:
                with self.subTest(name=name, value=value):
                    with self.assertRaises(ValueError):
                        entrypoint.build_config({**self.clair_env(), name: value})

    def test_scanner_flags_require_boolean_strings_and_notifications_require_scanner(self):
        for name in ("FEATURE_SECURITY_SCANNER", "FEATURE_SECURITY_NOTIFICATIONS"):
            for value in ("yes", "TRUE", ""):
                with self.subTest(name=name, value=value):
                    with self.assertRaises(ValueError):
                        entrypoint.build_config({**self.env, name: value})
        with self.assertRaises(ValueError):
            entrypoint.build_config({**self.env, "FEATURE_SECURITY_NOTIFICATIONS": "true"})

    def test_tls_and_account_creation(self):
        config = entrypoint.build_config(self.env)
        self.assertTrue(config["EXTERNAL_TLS_TERMINATION"])
        self.assertEqual(config["PREFERRED_URL_SCHEME"], "https")
        self.assertFalse(config["FEATURE_USER_CREATION"])
        self.assertFalse(config["FEATURE_USER_INITIALIZE"])
        self.env["QUAY_USER_INITIALIZE"] = "true"
        self.assertTrue(entrypoint.build_config(self.env)["FEATURE_USER_INITIALIZE"])

    def test_invalid_inputs_fail_before_writing(self):
        invalid = {
            "QUAY_HOSTNAME": ["", "https://registry.example.com", "host/path", "host:443", "-host"],
            "QUAY_ADMIN_USER": ["", "a", "UPPER", "admin name", "admin_", "admin..user"],
            "QUAY_SECRET_KEY": ["", "short"],
            "QUAY_DATABASE_SECRET_KEY": ["", "short"],
            "QUAY_DB_PASSWORD": ["", "short"],
            "QUAY_USER_INITIALIZE": ["yes", "TRUE"],
        }
        for name, values in invalid.items():
            for value in values:
                with self.subTest(name=name, value=value):
                    with self.assertRaises(ValueError):
                        entrypoint.build_config({**self.env, name: value})

    def test_valid_quay_usernames(self):
        for username in ("quayadmin", "admin.user", "admin-user", "admin_user", "12"):
            with self.subTest(username=username):
                config = entrypoint.build_config({**self.env, "QUAY_ADMIN_USER": username})
                self.assertEqual(config["SUPER_USERS"], [username])

    def test_redeploy_keeps_keys_and_updates_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            config = entrypoint.build_config(self.env)
            entrypoint.write_config(config, directory)
            self.env["QUAY_HOSTNAME"] = "new.example.com"
            entrypoint.write_config(entrypoint.build_config(self.env), directory)
            stored = json.loads((Path(directory) / "config.yaml").read_text())
            self.assertEqual(stored["SERVER_HOSTNAME"], "new.example.com")
            self.assertEqual(stored["DATABASE_SECRET_KEY"], config["DATABASE_SECRET_KEY"])
            self.assertEqual(stored["SECRET_KEY"], config["SECRET_KEY"])
            self.assertEqual(list(Path(directory).glob(".config-*")), [])
            if os.name != "nt":
                self.assertEqual(
                    stat.S_IMODE((Path(directory) / "config.yaml").stat().st_mode), 0o600
                )

    def test_changed_database_key_preserves_original_config(self):
        with tempfile.TemporaryDirectory() as directory:
            config = entrypoint.build_config(self.env)
            entrypoint.write_config(config, directory)
            original = (Path(directory) / "config.yaml").read_bytes()
            self.env["QUAY_DATABASE_SECRET_KEY"] = "QUAY_FIXTURE_ONLY-replacement-key-0000"
            with self.assertRaises(ValueError):
                entrypoint.write_config(entrypoint.build_config(self.env), directory)
            self.assertEqual((Path(directory) / "config.yaml").read_bytes(), original)

    def test_corrupt_config_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text("invalid configuration")
            with self.assertRaises(ValueError):
                entrypoint.write_config(entrypoint.build_config(self.env), directory)
            self.assertEqual(path.read_text(), "invalid configuration")


if __name__ == "__main__":
    unittest.main()
