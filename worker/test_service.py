import contextlib
import importlib.util
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import uuid
import threading
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "streamcut_service", Path(__file__).with_name("service.py")
)
service = importlib.util.module_from_spec(spec)
spec.loader.exec_module(service)


class WorkerIntegration(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.work = self.home / "jobs"
        self.work.mkdir()
        self.events = []
        self.uploads = []
        self.jobs = [
            {
                "id": "42",
                "lease": "test-lease",
                "mode": "channels",
                "focus": "secrets",
                "channels": [{"platform": "twitch", "handle": "example"}],
                "exclude_urls": ["seen"],
            }
        ]
        self.claims = {}
        self.drop_claim_replies = 0
        self.invalid_claim_response = False
        self.finish_status = 200
        self.upload_status = 200
        self.pulse_status = 200
        self.edits = 0
        test = self

        class Api(BaseHTTPRequestHandler):
            def reply(self, status, obj):
                content = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            def do_POST(self):
                assert self.path == "/api/worker"
                assert self.headers.get("Authorization") == "Bearer test-key"
                event = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.events.append(event)
                action = event["action"]
                if action == "claim":
                    request_id = event["requestId"]
                    assert str(uuid.UUID(request_id)) == request_id
                    if request_id not in test.claims:
                        test.claims[request_id] = test.jobs.pop() if test.jobs else None
                    if test.drop_claim_replies:
                        test.drop_claim_replies -= 1
                        self.close_connection = True
                        return
                    self.reply(
                        200,
                        {}
                        if test.invalid_claim_response
                        else {"job": test.claims[request_id]},
                    )
                    return
                self.reply(
                    test.finish_status
                    if action == "finish"
                    else test.pulse_status
                    if action == "pulse"
                    else 200,
                    {"ok": True},
                )

            def do_PUT(self):
                assert self.path == "/api/media/42"
                assert self.headers.get("X-Streamcut-Lease") == "test-lease"
                assert self.headers.get("Authorization") == "Bearer test-key"
                test.uploads.append(
                    self.rfile.read(int(self.headers["Content-Length"]))
                )
                self.reply(test.upload_status, {"ok": True})

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Api)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        (self.home / "cloud-url").write_text(
            f"http://127.0.0.1:{self.http.server_port}"
        )
        (self.home / "worker-key").write_text("test-key")
        self.cloud = service.Cloud(self.home)
        no_sleep = patch.object(service, "keep_awake", contextlib.nullcontext)
        no_sleep.start()
        self.addCleanup(no_sleep.stop)

    def produce(self, channels, directory, **kwargs):
        self.edits += 1
        self.assertEqual(channels, [{"platform": "twitch", "handle": "example"}])
        self.assertEqual(kwargs["exclude_urls"], ["seen"])
        self.assertEqual(kwargs["focus"], "secrets")
        kwargs["progress"]("Монтирую")
        (directory / "clip.mp4").write_bytes(b"example-video")
        return dict(
            title="Тест",
            source_url="https://twitch.tv/example",
            channel="example",
            platform="twitch",
            voice_mode="original",
            duration=4,
        )

    def test_request_id_survives_two_dropped_claim_responses_and_restart(self):
        self.drop_claim_replies = 2
        with (
            patch.object(service.time, "sleep") as delay,
            self.assertRaises(service.CloudError),
        ):
            service.run_once(self.cloud, self.work, self.produce)
        delay.assert_called_once_with(1)
        attempt = self.work / "claim-attempt"
        stored_id = json.loads(attempt.read_text())
        self.assertEqual(attempt.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.edits, 0)
        service.run_once(service.Cloud(self.home), self.work, self.produce)
        sent_ids = [e["requestId"] for e in self.events if e["action"] == "claim"]
        self.assertEqual(sent_ids, [stored_id] * 3)
        self.assertEqual(self.edits, 1)
        self.assertFalse(attempt.exists())

    def test_immediate_retry_recovers_when_only_first_response_is_lost(self):
        self.drop_claim_replies = 1
        with patch.object(service.time, "sleep") as delay:
            service.run_once(self.cloud, self.work, self.produce)
        delay.assert_called_once_with(1)
        sent_ids = [e["requestId"] for e in self.events if e["action"] == "claim"]
        self.assertEqual(len(sent_ids), 2)
        self.assertEqual(sent_ids[0], sent_ids[1])
        self.assertEqual(self.edits, 1)
        self.assertFalse((self.work / "claim-attempt").exists())

    def test_invalid_claim_response_preserves_id_until_confirmed_empty(self):
        self.jobs = []
        self.invalid_claim_response = True
        attempt = self.work / "claim-attempt"
        with self.assertRaises(service.CloudError):
            service.run_once(self.cloud, self.work, self.produce)
        old_id = json.loads(attempt.read_text())
        self.invalid_claim_response = False
        service.run_once(self.cloud, self.work, self.produce)
        self.assertFalse(attempt.exists())
        service.run_once(self.cloud, self.work, self.produce)
        sent_ids = [e["requestId"] for e in self.events if e["action"] == "claim"]
        self.assertEqual(sent_ids[:2], [old_id, old_id])
        self.assertNotEqual(old_id, sent_ids[2])

    def test_claim_is_replayed_after_disk_write_failure(self):
        write = service.atomic_json

        def crash_before_job_save(path, data):
            if path.name == "job.json":
                raise OSError("simulated disk error")
            write(path, data)

        with (
            patch.object(service, "atomic_json", crash_before_job_save),
            self.assertRaises(OSError),
        ):
            service.run_once(self.cloud, self.work, self.produce)
        old_id = json.loads((self.work / "claim-attempt").read_text())
        service.run_once(service.Cloud(self.home), self.work, self.produce)
        self.assertEqual(list(self.claims), [old_id])
        self.assertEqual(self.edits, 1)

    def test_retry_after_cloud_failure_reuses_render(self):
        self.finish_status = 503
        with self.assertRaises(service.CloudError):
            service.run_once(self.cloud, self.work, self.produce)
        self.assertTrue((self.work / "active" / "clip.mp4").is_file())
        self.finish_status = 200
        service.run_once(self.cloud, self.work, self.produce)
        self.assertEqual(self.edits, 1)
        self.assertEqual(self.uploads, [b"example-video", b"example-video"])
        self.assertFalse((self.work / "active").exists())
        self.assertTrue(
            any(e["action"] == "finish" and e["duration"] == 4 for e in self.events)
        )

    def test_rejected_upload_is_terminal(self):
        self.upload_status = 413
        service.run_once(self.cloud, self.work, self.produce)
        self.assertEqual(self.edits, 1)
        self.assertEqual([event["action"] for event in self.events].count("fail"), 1)
        self.assertFalse((self.work / "active").exists())

    def test_expired_lease_does_not_edit_or_upload(self):
        self.pulse_status = 409
        service.run_once(self.cloud, self.work, self.produce)
        self.assertEqual(self.edits, 0)
        self.assertEqual(self.uploads, [])
        self.assertFalse((self.work / "active").exists())

    def test_source_failure_reported_without_payload_or_secret(self):
        def fail(*args, **kwargs):
            raise RuntimeError("https://test.invalid/download?token=private-value")

        service.run_once(self.cloud, self.work, fail)
        failure = next(e for e in self.events if e["action"] == "fail")
        self.assertNotIn("private-value", failure["message"])
        self.assertEqual(self.uploads, [])
        self.assertFalse((self.work / "active").exists())


if __name__ == "__main__":
    unittest.main()
