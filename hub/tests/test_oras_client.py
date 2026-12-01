"""Checks which registries get a login.

Run from hub/: python -m unittest tests.test_oras_client
"""

import os
import unittest
from unittest import mock

from publish import publish


CREDENTIALS = ("REGISTRY_USERNAME", "REGISTRY_PASSWORD", "ORAS_AUTH_BACKEND", "ORAS_INSECURE")


class OrasClientTest(unittest.TestCase):
    def setUp(self):
        # No .env and no credentials in the environment.
        patches = [
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(publish, "load_dotenv", lambda: None),
            mock.patch.object(publish.oras.client, "OrasClient"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        for name in CREDENTIALS:
            os.environ.pop(name, None)
        self.client_class = publish.oras.client.OrasClient

    def test_publishing_without_credentials_fails(self):
        with self.assertRaisesRegex(Exception, "username or password missing"):
            publish.get_oras_client("registry.example.org")
        self.client_class.return_value.login.assert_not_called()

    def test_empty_credentials_fail(self):
        # GitHub Actions sets a missing secret to an empty string.
        os.environ.update(REGISTRY_USERNAME="", REGISTRY_PASSWORD="", ORAS_AUTH_BACKEND="token")
        with self.assertRaisesRegex(Exception, "username or password missing"):
            publish.get_oras_client("registry.example.org")

    def test_missing_auth_backend_fails(self):
        os.environ.update(REGISTRY_USERNAME="user", REGISTRY_PASSWORD="secret")
        with self.assertRaisesRegex(Exception, "auth backend missing"):
            publish.get_oras_client("registry.example.org")

    def test_publishing_with_credentials_logs_in(self):
        os.environ.update(REGISTRY_USERNAME="user", REGISTRY_PASSWORD="secret", ORAS_AUTH_BACKEND="token")
        publish.get_oras_client("registry.example.org")
        self.client_class.assert_called_once_with(auth_backend="token", insecure=False)
        self.client_class.return_value.login.assert_called_once_with(username="user", password="secret")

    def test_pulling_from_a_public_registry_does_not_log_in(self):
        publish.get_oras_client("registry.example.org", login=False)
        self.client_class.assert_called_once_with(hostname="registry.example.org")
        self.client_class.return_value.login.assert_not_called()

    def test_loopback_registry_does_not_log_in(self):
        publish.get_oras_client("localhost:5000")
        self.client_class.assert_called_once_with(hostname="localhost:5000", insecure=True)
        self.client_class.return_value.login.assert_not_called()


if __name__ == "__main__":
    unittest.main()
