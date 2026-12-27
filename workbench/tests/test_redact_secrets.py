"""Fast behavioral and ReDoS regression tests for secret redaction and server regexes."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from workbench.server.git_ops import _INFRA_LOG_SIGNATURE_RE, redact_secrets
from workbench.server.projects import _justfile_has_target

TIER = "fast"


class RedactSecretsTests(unittest.TestCase):
    def test_adversarial_inputs_complete_in_linear_time(self) -> None:
        """Adversarial inputs containing 'secret' and long non-matching runs stay well under 50ms."""
        adversarial_cases = [
            "secret" + "a" * 100 + "!",
            "secret" + "_a" * 50 + "!",
            "secret" + " a" * 50 + "!",
            "secret" + "-a" * 50 + "!",
            "secret" + "a" * 10_000 + "!",
            "a" * 10_000,
            "secret" * 1_000 + "!",
            "api" + " " * 5_000 + "key=123456",
            "http://" + "a" * 5_000 + ":" + "b" * 5_000,
        ]
        for payload in adversarial_cases:
            with self.subTest(prefix=payload[:32], length=len(payload)):
                t0 = time.perf_counter()
                out = redact_secrets(payload)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.assertLess(
                    elapsed_ms,
                    50.0,
                    f"redact_secrets took {elapsed_ms:.2f}ms on len={len(payload)} ({payload[:24]!r})",
                )
                self.assertEqual(out, payload)

    def test_redacts_env_vars_and_inline_secret_formats(self) -> None:
        """Expected env-var assignments, inline key/value secrets, and token patterns are redacted."""
        cases = [
            ("SECRET=my_super_secret_val", "my_super_secret_val", "SECRET=[REDACTED]"),
            (
                "AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI_K7MDENG_bPxRfiCY",
                "wJalrXUtnFEMI_K7MDENG_bPxRfiCY",
                "AWS_SECRET_ACCESS_KEY=[REDACTED]",
            ),
            ("CLIENT_SECRET='client_secret_999'", "client_secret_999", "CLIENT_SECRET=[REDACTED]"),
            ('API_KEY="inline_api_key_value"', "inline_api_key_value", "API_KEY=[REDACTED]"),
            (
                "GEMINI_API_KEY=AIzaSyNotRealKey123456789012345678",
                "AIzaSyNotRealKey123456789012345678",
                "GEMINI_API_KEY=[REDACTED]",
            ),
            ("DB_PASSWORD=p4ssw0rd_value_99", "p4ssw0rd_value_99", "DB_PASSWORD=[REDACTED]"),
            ("passwd: root_password_val", "root_password_val", "passwd=[REDACTED]"),
            ("ACCESS_TOKEN=tok_access_123456", "tok_access_123456", "ACCESS_TOKEN=[REDACTED]"),
            ("service_token=tok_service_123456", "tok_service_123456", "service_token=[REDACTED]"),
            ("api key: custom_inline_key_123", "custom_inline_key_123", "api key=[REDACTED]"),
            ("secret key = custom_secret_val_1", "custom_secret_val_1", "secret key=[REDACTED]"),
            ("access token: bearer_tok_123456", "bearer_tok_123456", "access token=[REDACTED]"),
            ("Bearer abcdefghijklmnopqrstuv", "abcdefghijklmnopqrstuv", "Bearer [REDACTED]"),
            (
                "postgres://admin:verysecretpass@db.internal:5432/prod",
                "verysecretpass",
                "postgres://admin:[REDACTED]@db.internal:5432/prod",
            ),
        ]
        for raw, secret_val, expected in cases:
            with self.subTest(raw=raw):
                redacted = redact_secrets(raw)
                self.assertNotIn(secret_val, redacted)
                self.assertEqual(redacted, expected)

    def test_preserves_non_secret_identifiers_and_short_values(self) -> None:
        """Normal identifiers, token counts, and short non-secret values are untouched."""
        safe_samples = [
            "input_tokens=200000",
            "SECRET=12345",
            "Check secret_rotation_policy before deploying.",
            "secret_feature_flag_enabled is true",
        ]
        for text in safe_samples:
            with self.subTest(text=text):
                self.assertEqual(redact_secrets(text), text)

    def test_audited_server_regexes_avoid_quadratic_backtracking(self) -> None:
        """Other audited server regexes handle long whitespace runs in linear time and keep matching."""
        for payload in ("status" + " " * 10_000 + "999", "exit code" + " " * 10_000 + "999"):
            t0 = time.perf_counter()
            self.assertIsNone(_INFRA_LOG_SIGNATURE_RE.search(payload))
            self.assertLess((time.perf_counter() - t0) * 1000.0, 50.0)

        for hit in ("status: 137", "status = 137", "exited with code 137", "status 137"):
            self.assertIsNotNone(_INFRA_LOG_SIGNATURE_RE.search(hit), f"Expected match for {hit!r}")

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "justfile").write_text("switch" + " " * 10_000 + "\nbuild target:\n  echo ok\n", encoding="utf-8")
            t0 = time.perf_counter()
            self.assertFalse(_justfile_has_target(repo, "switch"))
            self.assertLess((time.perf_counter() - t0) * 1000.0, 50.0)
            self.assertTrue(_justfile_has_target(repo, "build"))


if __name__ == "__main__":
    unittest.main()
