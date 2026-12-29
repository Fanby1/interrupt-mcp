import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from interrupt_v2 import provider
from interrupt_v2.dispatch import WrongTarget


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.root / "source.toml"
        self.home = self.root / "profile"
        self.home.mkdir()
        self.config.write_text("""
model_provider = "third_party"
model = "fixture"
[model_providers.third_party]
base_url = "https://provider.invalid/v1/"
name = "Provider"
experimental_bearer_token = "test-secret"
http_headers = { "X-Scope" = "private-header" }
""", encoding="utf8")
        provider.configure(self.home, self.config)

    def test_no_credential_in_profile_or_arguments(self):
        args, env, info = provider.prepare(self.home)
        self.assertIn("test-secret", env.values())
        self.assertIn("private-header", env.values())
        public = json.dumps([args, info]) + (self.home / "provider.json").read_text()
        for value in env.values():
            self.assertNotIn(value, public)

    def test_rotate_credentials_invalidates_binding(self):
        old = provider.prepare(self.home)[2]
        self.config.write_text(self.config.read_text().replace("test-secret", "other-secret"))
        with self.assertRaisesRegex(ValueError, "changed"):
            provider.prepare(self.home)
        provider.configure(self.home, self.config)
        self.assertNotEqual(old["generation"], provider.prepare(self.home)[2]["generation"])

    def test_env_key_and_endpoint_validation(self):
        self.config.write_text(self.config.read_text().replace(
            'experimental_bearer_token = "test-secret"', 'env_key = "TEST_KEY"'))
        with patch.dict(os.environ, TEST_KEY="environment-key"):
            provider.configure(self.home, self.config)
            self.assertIn("environment-key", provider.prepare(self.home)[1].values())
        self.config.write_text(self.config.read_text().replace("https://", "https://secret@"))
        with self.assertRaises(ValueError):
            provider.configure(self.home, self.config)

    async def test_match_default_and_thread_or_fail_closed(self):
        info = {"provider": provider.prepare(self.home)[2]}
        client = AsyncMock()
        summary = dict(id="third_party", baseUrl="https://provider.invalid/v1")
        state = dict(defaultProviderId="third_party", data=[summary])
        client.request.return_value = state
        target = dict(modelProvider="third_party")
        ref = await provider.identity(client, info, target)
        self.assertTrue(ref.startswith("profile:"))
        with self.assertRaises(WrongTarget):
            await provider.identity(client, info, dict(modelProvider="other"))
        for mutation in (dict(defaultProviderId="other"), dict(data=[]),
                         dict(data=[dict(summary, baseUrl="https://other.invalid")])):
            client.request.return_value = dict(state, **mutation)
            with self.assertRaises(WrongTarget):
                await provider.identity(client, info, target)
        self.assertEqual({a.args[0] for a in client.request.await_args_list}, {"modelProvider/list"})
