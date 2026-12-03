import json
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

import app
from benchmark import measured_request
from store import Store


async def synthetic_sample(endpoint, key, config, prompt, case, client):
    return {"created": time.time(), "status": "ok", "prompt": prompt,
            "response": "合成回答", "http_status": 200, "ttft_ms": 100,
            "answer_ms": 200, "e2e_ms": 800, "prompt_tokens": 10, "output_tokens": 100}


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(app, "measured_request", synthetic_sample))
        self.enterContext(patch.object(app, "SCHEDULE_TICK", 0.05))
        base = "http://127.0.0.1:8765"
        self.client = self.enterContext(TestClient(app.create_app(self.directory),
                                         base_url=base, client=("127.0.0.1", 50000)))
        setup = self.request("POST", "/api/auth/setup", username="admin", password="test-password")
        self.client.headers["X-CSRF-Token"] = setup["csrf"]
        self.store = Store(self.directory)

    def request(self, method, path, **body):
        response = self.client.request(method, path, json=None if method == "GET" else body)
        self.assertTrue(response.is_success, response.text)
        return response.json()

    def endpoint(self, model, **fields):
        payload = {"name": model, "model": model, "base_url": "http://127.0.0.1:9090/v1", **fields}
        return self.request("POST", "/api/endpoints", **payload)

    def job(self, endpoint_id):
        job = self.request("POST", "/api/jobs", endpoint_id=endpoint_id, count=1)
        return self.wait_for(lambda: self.request("GET", "/api/jobs/" + job["id"]),
                             lambda result: result["status"] == "completed")

    def wait_for(self, read, done):
        for _ in range(100):
            result = read()
            if done(result):
                return result
            time.sleep(0.02)
        self.fail(f"后台任务未在期限内结束: {result}")

    def test_deleted_endpoint_id_is_never_reused(self):
        old = self.endpoint("old-model")
        job = self.job(old["id"])
        self.request("DELETE", f'/api/endpoints/{old["id"]}')
        new = self.endpoint("new-model")
        self.assertGreater(new["id"], old["id"])
        dashboard = self.request("GET", "/api/dashboard")
        rows = {row["id"]: row for row in dashboard["endpoints"]}
        self.assertEqual(rows[new["id"]]["count"], 0)
        self.assertEqual(rows[old["id"]]["model"], "old-model")
        self.assertEqual(self.request("GET", "/api/jobs/" + job["id"])["samples"][0]["status"], "ok")

    def test_history_is_split_when_model_changes(self):
        old = self.endpoint("old-model")
        self.job(old["id"])
        new = self.request("PUT", f'/api/endpoints/{old["id"]}', name="修改后的模型",
                           model="new-model", base_url=old["base_url"])
        self.assertEqual(new["revision"], 2)
        self.assertEqual(self.request("GET", f'/api/dashboard?endpoint_id={old["id"]}')["summary"]["count"], 0)
        history = self.request("GET", f'/api/dashboard?endpoint_id={old["id"]}&history=true')
        self.assertEqual({row["model"]: row["count"] for row in history["endpoints"]},
                         {"old-model": 1, "new-model": 0})

    def test_non_probe_schedule_can_be_seen(self):
        endpoint = self.endpoint("scheduled", schedule_minutes=5, schedule_scenario="chat")
        self.store.execute("UPDATE endpoints SET next_run=0 WHERE id=?", (endpoint["id"],))
        snapshot = self.wait_for(lambda: self.request("GET", "/api/inspections?scenario=chat"),
                                 lambda result: result["summary"]["count"] > 0)
        self.assertEqual(snapshot["summary"]["count"], 1)
        self.assertEqual(snapshot["endpoints"][0]["last_schedule"]["sample_status"], "ok")
        self.assertGreater(snapshot["endpoints"][0]["next_run"], time.time())
        self.assertEqual(self.request("GET", "/api/inspections")["summary"]["count"], 0)

    def test_connection_check_and_searchable_report(self):
        endpoint = self.endpoint("search-me")
        verified = self.request("POST", "/api/endpoints/check", base_url=endpoint["base_url"], model=endpoint["model"])
        self.assertTrue(verified["ok"])
        self.assertTrue(verified["streaming"])
        job = self.job(endpoint["id"])
        matching = self.request("GET", "/api/job-history?q=search-me&status=completed&limit=1")
        self.assertEqual([item["id"] for item in matching["items"]], [job["id"]])
        rerun = self.request("POST", "/api/jobs/" + job["id"] + "/rerun")
        self.assertNotEqual(job["id"], rerun["id"])
        self.assertEqual(json.loads(job["config"]), json.loads(rerun["config"]))

    def test_reports_can_share_metrics_without_original_text(self):
        endpoint = self.endpoint("private-content")
        job = self.request("POST", "/api/jobs", endpoint_id=endpoint["id"], suite="custom",
                           profile="custom", prompt="只给创建者看", share_content=False, count=1)
        job = self.wait_for(lambda: self.request("GET", "/api/jobs/" + job["id"]),
                            lambda result: result["status"] == "completed")
        self.assertIn("只给创建者看", job["samples"][0]["prompt"])
        self.request("POST", "/api/users", username="viewer", password="test-password", role="viewer")
        viewer = self.request("POST", "/api/auth/login", username="viewer", password="test-password")
        self.client.headers["X-CSRF-Token"] = viewer["csrf"]
        restricted = self.request("GET", "/api/jobs/" + job["id"])
        self.assertFalse(restricted["content_visible"])
        self.assertEqual(restricted["samples"][0]["status"], "ok")
        self.assertNotIn("只给创建者看", json.dumps(restricted, ensure_ascii=False))
        self.assertNotIn("prompt", restricted["samples"][0])


class StreamingTests(unittest.IsolatedAsyncioTestCase):
    async def test_anonymous_request_omits_authorization(self):
        async def handler(request):
            self.assertNotIn("authorization", request.headers)
            event = {"choices": [{"delta": {"content": "你好"}, "finish_reason": "stop"}]}
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text="data: " + json.dumps(event) + "\n\ndata: [DONE]\n\n")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            sample = await measured_request({"model": "open", "base_url": "http://127.0.0.1:9090/v1"},
                                            "", {"timeout": 5}, "hello", client=client)
        self.assertEqual(sample["status"], "ok", sample)
        self.assertEqual(sample["response"], "你好")
