import hashlib
import hmac
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "controller"))

import tripo_adapter
import workflow
from dispersed_client import DispersedError, signed_request, ssh_endpoint
from launcher import stop_launcher


class LauncherTests(unittest.TestCase):
    def test_api_signature_and_query_share_wire_format(self):
        request = signed_request("PUT", "/v1/jobs/test/cancel",
                                 {"page": 1, "filter[job_uuid]": "a b"}, {"reason": "Done", "n": 1},
                                 "pk_demo", "sk_demo", "1706918400000", "0" * 32)
        body = b'{"n":1,"reason":"Done"}'
        query = "filter%5Bjob_uuid%5D=a%20b&page=1"
        end = hashlib.sha256(body).hexdigest()
        sign = hmac.new(b"sk_demo", f"pk_demo|1706918400000|{'0' * 32}|PUT|/v1/jobs/test/cancel|{query}|{end}".encode(),
                        "sha256").hexdigest()
        self.assertEqual(request.get_header("X-signature"), sign)
        self.assertEqual(request.data, body)
        self.assertTrue(request.full_url.endswith("?" + query))

    def test_selects_the_published_ssh_port(self):
        self.assertEqual(ssh_endpoint({"node_urls": [
            {"hostname": "mlpipe2-us-east-1.proxy.dispersed.com", "port": 14610, "protocol": "tcp",
             "description": "SSH"},
            {"hostname": "mlpipe2-us-east-1.proxy.dispersed.com", "port": 15000, "protocol": "https",
             "tls": True},
        ]}), ("mlpipe2-us-east-1.proxy.dispersed.com", 14610))
        with self.assertRaises(DispersedError):
            ssh_endpoint({"node_urls": [{"hostname": "unrelated.example", "port": 22, "protocol": "ssh"}]})

    def run_fixture(self, fail_second):
        with tempfile.TemporaryDirectory(prefix="Dispersed inbox test ") as directory:
            root = Path(directory)
            paths = [root / "inbox" / name / "Same picture.png" for name in ("group A", "group B")]
            for path in paths:
                path.parent.mkdir(parents=True)
                Image.new("RGB", (12, 12), "red").save(path)
            key = root / "fake key"
            key.write_text("offline test fixture")
            key.with_suffix(".pub").write_text("ssh-ed25519 AAAA offline-test")
            bootstrap = root / "bootstrap.sh"
            bootstrap.touch()
            api = Mock()
            api.quote.return_value = {"hardware_summary": {"gpu_model_label": "RTX 3090"},
                                      "pricing": {"hourly_rate_usd": 0.15}, "region_code": "test"}
            api.create.return_value = {"uuid": "offline-job"}
            api.ready_run.return_value = ({"uuid": "offline-run"}, ("test.proxy.dispersed.com", 1234))
            api.cost.return_value = {"simulation": True}
            encoded = io.BytesIO()
            Image.new("RGB", (12, 12), "red").save(encoded, "WEBP")
            seed_result = b"fixture output"
            checksum = hashlib.sha256(seed_result).hexdigest()
            recovery = []
            settings = {"identity_path": str(key), "allowed_ips": ["192.0.2.1/32"]}
            for i in (1, 2):
                recovery.append({
                    "input": f"{i:04d}_Same_picture.png",
                    "state": "failed" if i == 2 and fail_second else "complete",
                    "gaussians": 393216, "all_ply_floats_finite": True, "splat_geometry_valid": True,
                    "ply_bytes": len(seed_result), "splat_bytes": len(seed_result),
                    "ply_sha256": checksum, "splat_sha256": checksum,
                })

            def command(command, limit=35, output=None):
                if output:
                    with tarfile.open(fileobj=output, mode="w") as archive:
                        for item in recovery:
                            if item["state"] == "failed":
                                continue
                            name = Path(item["input"]).stem
                            for file, data in [("out.ply", seed_result), ("out.splat", seed_result),
                                               ("out_input.webp", encoded.getvalue())]:
                                entry = tarfile.TarInfo(f"{name}/{file}")
                                entry.size = len(data)
                                archive.addfile(entry, io.BytesIO(data))
                    return None
                if "progress.json" in command:
                    return json.dumps({"runs": recovery}).encode()
                if "bootstrap.exit" in command:
                    return b"2\n" if fail_second else b"0\n"
                return b""

            with patch.object(workflow, "SSH") as client, patch.object(tripo_adapter, "payload_files", return_value=(bootstrap, {})):
                client.return_value.command.side_effect = command
                if fail_second:
                    with self.assertRaisesRegex(DispersedError, "Recovered 1/2"):
                        workflow.dispatch(api, tripo_adapter, root, settings, paths, 0.20, 15)
                else:
                    workflow.dispatch(api, tripo_adapter, root, settings, paths, 0.20, 15)
            count = 1 if fail_second else 2
            self.assertEqual(len(list((root / "output").rglob("*.splat"))), count)
            self.assertEqual(len(list((root / "completed").rglob("*.png"))), count)
            self.assertEqual(paths[1].exists(), fail_second)
            self.assertFalse((root / "processing" / ".dispersed-active.json").exists())
            self.assertEqual(api.create.call_args.args[-1], ["192.0.2.1/32"])
            api.stop.assert_called_once()

    def test_round_trip_with_duplicate_names(self):
        self.run_fixture(fail_second=False)

    def test_partial_result_preserves_retryable_source(self):
        self.run_fixture(fail_second=True)

    def test_stop_uses_saved_job_and_returns_interrupted_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = root / "processing" / "dispersed-interrupted"
            staged = session / "sources" / "radio.png"
            staged.parent.mkdir(parents=True)
            staged.write_bytes(b"source image")
            current = root / "processing" / ".dispersed-active.json"
            workflow.json_file(current, {
                "title": "offline interrupted run",
                "session": str(session),
                "submitted": True,
                "job_id": "recorded-job",
            })
            workflow.json_file(session / "input-manifest.json", [{
                "original": "radio.png", "name": "0001_radio.png", "sha256": "fixture",
            }])
            api = Mock()
            api.stop.side_effect = DispersedError("Shutdown unconfirmed")
            with patch("launcher.client", return_value=api):
                with self.assertRaisesRegex(DispersedError, "Shutdown unconfirmed"):
                    stop_launcher(root, root / "inbox", tripo_adapter.NAME)
                self.assertTrue(current.exists())
                self.assertTrue(staged.exists())
                api.stop.side_effect = None
                stop_launcher(root, root / "inbox", tripo_adapter.NAME)
            self.assertEqual(api.stop.call_args.args[0], "recorded-job")
            self.assertEqual((root / "inbox" / "radio.png").read_bytes(), b"source image")
            self.assertFalse(current.exists())

    def test_release_contains_pinned_payload(self):
        bootstrap, files = tripo_adapter.payload_files({})
        self.assertTrue(bootstrap.is_file())
        self.assertTrue(all(path.is_file() for path in files.values()))
        self.assertNotIn(b"\r", bootstrap.read_bytes())

    def test_shared_prompt_returns_with_the_image_that_needs_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = root / "processing"
            sources = session / "sources"
            sources.mkdir(parents=True)
            sidecar = {"original": "scene.txt", "sha256": "prompt-hash"}
            items = []
            for name in ("scene.jpg", "scene.png"):
                (sources / name).touch()
                items.append({"original": name, "name": f"source-{name}", "sha256": name,
                              "sidecars": [sidecar]})
            (sources / "scene.txt").write_text("chair,lamp")
            inbox, completed = root / "inbox", root / "completed"
            workflow.retry_or_complete(session, items, {"source-scene.jpg": "scene"},
                                       inbox, completed)
            self.assertTrue((completed / "scene.jpg").exists())
            self.assertTrue((inbox / "scene.png").exists())
            self.assertEqual((inbox / "scene.txt").read_text(), "chair,lamp")


if __name__ == "__main__":
    unittest.main()
