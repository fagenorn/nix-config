"""Streaming latency settings and SSE no-transform patch for eleven-m5 oMLX.

Reads the declaration through tests/host_readings.py and exercises real `omlx-configure.py`
with the host's pinned GNU `patch` binary and `patches/omlx/sse-no-transform.patch`.
Run: just test-files tests/test_omlx_streaming.py
"""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from . import host_readings

TIER = "integration"

ROOT = Path(__file__).resolve().parents[1]
CONFIGURE_SCRIPT = ROOT / "hosts/darwin/eleven-m5/omlx-configure.py"
SSE_PATCH = ROOT / "patches/omlx/sse-no-transform.patch"


def _minimal_server_py() -> str:
    """Minimal omlx/server.py placing all 5 SSE header blocks at their upstream line offsets."""
    blocks = {
        3978: [
            "            ),",
            '            media_type="text/event-stream",',
            '            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},',
            "        )",
            "",
        ],
        4977: [
            "                headers={",
            '                    "X-Accel-Buffering": "no",',
            '                    "Cache-Control": "no-cache",',
            "                    _REQUEST_ID_HEADER: inference_request_id,",
            "                },",
        ],
        5651: [
            "            sse_headers = {",
            '                "X-Accel-Buffering": "no",',
            '                "Cache-Control": "no-cache",',
            "                _REQUEST_ID_HEADER: inference_request_id,",
            "            }",
        ],
        8615: [
            "                headers={",
            '                    "X-Accel-Buffering": "no",',
            '                    "Cache-Control": "no-cache",',
            "                    _REQUEST_ID_HEADER: inference_request_id,",
            "                },",
        ],
        9440: [
            "            sse_headers = {",
            '                "X-Accel-Buffering": "no",',
            '                "Cache-Control": "no-cache",',
            "                _REQUEST_ID_HEADER: inference_request_id,",
            "            }",
        ],
    }
    lines: list[str] = []
    for start_line, chunk in sorted(blocks.items()):
        while len(lines) + 1 < start_line:
            lines.append("")
        lines.extend(chunk)
    return "\n".join(lines) + "\n"


def _minimal_web_search_py() -> str:
    return (
        "def web_search():\n"
        "            _stream(message),\n"
        '            media_type="text/event-stream",\n'
        '            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},\n'
        "        )\n"
        "    return JSONResponse(message)\n"
    )


class OmlxStreamingConfigTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.got = host_readings.read("eleven-m5", "omlx")

    def _pinned_gnu_patch(self) -> str:
        match = re.search(r"--patch-bin\s+(\S+)", self.got["configure"])
        self.assertIsNotNone(match, "omlx-configure must name --patch-bin")
        assert match is not None
        return match.group(1)

    def test_burst_decode_is_disabled_and_memory_ceiling_is_preserved(self):
        self.assertEqual(self.got["server"]["server"]["burst_decode_mode"], "off")
        self.assertIs(self.got["server"]["scheduler"]["chunked_prefill"], True)
        self.assertEqual(
            self.got["server"]["memory"],
            {"memory_guard_tier": "custom", "memory_guard_custom_ceiling_gb": 192},
        )

    def test_sse_no_transform_patch_is_wired_into_omlx_configure(self):
        self.assertIn("sse-no-transform.patch", self.got["configure"])

    def test_omlx_configure_applies_sse_no_transform_patch_and_burst_off_idempotently(self):
        patch_bin = self._pinned_gnu_patch()
        if not Path(patch_bin).exists():
            # Pure Linux eval / cross-arch CI where darwin store path is not built locally.
            self.skipTest(f"pinned patch binary not materialized locally: {patch_bin}")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site_packages = root / "site-packages"
            server_py = site_packages / "omlx" / "server.py"
            web_search_py = site_packages / "omlx" / "api" / "anthropic_web_search.py"
            web_search_py.parent.mkdir(parents=True)
            server_py.write_text(_minimal_server_py(), encoding="utf-8")
            web_search_py.write_text(_minimal_web_search_py(), encoding="utf-8")

            state_dir = root / "state"
            state_dir.mkdir()
            server_json = state_dir / "settings.json"
            server_json.write_text(
                json.dumps(
                    {
                        "auth": {"api_key": "keep-secret"},
                        "server": {"burst_decode_mode": "aggressive", "port": 8000},
                    }
                ),
                encoding="utf-8",
            )
            desired_models = root / "models.json"
            desired_models.write_text(json.dumps({}), encoding="utf-8")
            desired_server = root / "server.json"
            desired_server.write_text(json.dumps(self.got["server"]), encoding="utf-8")

            cmd = [
                sys.executable,
                str(CONFIGURE_SCRIPT),
                "--state-dir",
                str(state_dir),
                "--site-packages",
                str(site_packages),
                "--patch-bin",
                patch_bin,
                "--patch",
                str(SSE_PATCH),
                "--model-settings",
                str(desired_models),
                "--server-settings",
                str(desired_server),
            ]
            first = subprocess.run(cmd, text=True, capture_output=True)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            payload = json.loads(first.stdout)
            self.assertTrue(payload["changed"])
            self.assertEqual(payload["applied_patches"], ["sse-no-transform.patch"])

            patched_server = server_py.read_text(encoding="utf-8")
            self.assertEqual(patched_server.count('"Cache-Control": "no-cache, no-transform"'), 5)
            self.assertNotIn('"Cache-Control": "no-cache"', patched_server)
            self.assertEqual(patched_server.count('"X-Accel-Buffering": "no"'), 5)

            patched_search = web_search_py.read_text(encoding="utf-8")
            self.assertEqual(patched_search.count('"Cache-Control": "no-cache, no-transform"'), 1)
            self.assertNotIn('"Cache-Control": "no-cache"', patched_search)

            merged_server = json.loads(server_json.read_text(encoding="utf-8"))
            self.assertEqual(merged_server["auth"]["api_key"], "keep-secret")
            self.assertEqual(merged_server["server"]["burst_decode_mode"], "off")
            self.assertEqual(merged_server["memory"]["memory_guard_tier"], "custom")
            self.assertEqual(merged_server["memory"]["memory_guard_custom_ceiling_gb"], 192)
            self.assertEqual(server_json.stat().st_mode & 0o777, 0o600)

            marker = state_dir / ".restart-needed"
            reasons = marker.read_text(encoding="utf-8").splitlines()
            self.assertIn("patch sse-no-transform.patch applied", reasons)
            self.assertIn("settings.json server/burst_decode_mode", reasons)
            marker.unlink()

            # Second run must be a clean idempotent no-op.
            second = subprocess.run(cmd, text=True, capture_output=True)
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            second_payload = json.loads(second.stdout)
            self.assertFalse(second_payload["changed"])
            self.assertEqual(second_payload["applied_patches"], [])
            self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
