import json
import os
import unittest
import uuid
from unittest.mock import Mock, patch

import test_mobile as support
from app import Meal


def ingredient(name, amount, unit="g"):
    return dict(name=name, amount=amount, unit=unit)


def key():
    return str(uuid.uuid4())


class CookingTests(unittest.TestCase):
    setUp = support.MobileTests.setUp
    tearDown = support.MobileTests.tearDown
    post = support.MobileTests.post

    def open_drafts(self, profile):
        return self.client.get(f"/api/v2/cooking?user_id={profile.id}", headers=self.headers).json["drafts"]

    def test_collection_revision_and_portion_logging(self):
        data = dict(user_id=self.b.id, name="Cheese sauce", request_key=key(),
            ingredients=[ingredient("butter", 50), ingredient("cheese", 150)])
        with patch("analysis_engine.analyze") as provider:
            first = self.post("/cooking", data)
            self.assertEqual(first.status_code, 201, first.json)
            draft = first.json
            self.assertEqual(draft["result"]["status"], "collecting")
            self.assertEqual(self.post("/cooking", data).json["id"], draft["id"])
            self.assertEqual(self.post("/cooking", dict(data, name="Other")).status_code, 409)
            self.assertEqual(self.open_drafts(self.a), [])
            self.assertEqual(self.open_drafts(self.b)[0]["cooking"]["ingredients"], data["ingredients"])
            route = f"/api/v2/cooking/{draft['id']}"
            change = dict(revision=draft["revision"],
                          ingredients=[ingredient("butter", 50), ingredient("cheese", 120), ingredient("milk", 200, "ml")])
            edited = self.client.put(route, json=change, headers=self.headers)
            self.assertEqual(edited.status_code, 200, edited.json)
            self.assertEqual(self.client.put(route, json=change, headers=self.headers).status_code, 409)
            self.assertEqual(Meal.query.count(), 0)
            provider.assert_not_called()

        with patch("analysis_engine.analyze", return_value=support.result()) as provider:
            finished = self.client.post(route + "/finish", json={"revision": edited.json["revision"]}, headers=self.headers)
            self.assertEqual(finished.status_code, 200, finished.json)
            self.assertEqual(provider.call_args.args[0]["cooking"]["ingredients"], change["ingredients"])
        self.assertEqual(Meal.query.count(), 0)
        data = dict(revision=finished.json["revision"], eaten_at="2026-11-09T12:00:00+02:00",
                    timezone="Europe/Bucharest", portion_percent=25)
        path = f"/analyses/{draft['id']}/save"
        self.assertEqual(self.post(path, dict(data, portion_percent=125)).status_code, 400)
        saved = self.post(path, data)
        self.assertEqual(saved.status_code, 201, saved.json)
        self.assertEqual(saved.json["description"], "Cheese sauce")
        self.assertEqual(saved.json["user_id"], self.b.id)
        self.assertEqual(saved.json["calories"], 32.5)
        self.assertEqual(saved.json["weight"], 50)
        self.assertEqual(self.post(path, data).json["id"], saved.json["id"])
        self.assertEqual(self.post(path, dict(data, portion_percent=50)).status_code, 409)
        self.assertEqual(Meal.query.count(), 1)
        self.assertEqual(self.open_drafts(self.b), [])

    def test_clarify_and_discard_lifecycle(self):
        created = self.post("/cooking", dict(user_id=self.a.id, request_key=key(),
            ingredients=[ingredient("oil", None, "")])).json
        draft_id = created["id"]
        correction = dict(revision=1, text="20 ml")
        self.assertEqual(self.post(f"/analyses/{draft_id}/clarifications", correction).status_code, 400)
        result = dict(status="clarify", ingredients=[], questions=["How much oil?"])
        with patch("analysis_engine.analyze", side_effect=[result, support.result()]):
            estimated = self.post(f"/cooking/{draft_id}/finish", dict(revision=1))
            self.assertEqual(estimated.json["result"]["questions"], ["How much oil?"])
            clarified = self.post(f"/analyses/{draft_id}/clarifications", dict(correction, revision=2))
            self.assertEqual(clarified.json["result"]["status"], "ready")
        deleted = self.client.delete(f"/api/v2/cooking/{draft_id}", json=dict(revision=3), headers=self.headers)
        self.assertEqual(deleted.status_code, 200, deleted.json)
        self.assertEqual(self.open_drafts(self.a), [])
        self.assertEqual(Meal.query.count(), 0)

    def test_assistant_dispatches_and_resumes_real_draft(self):
        self.assertEqual(self.client.post("/assistant", json={}).status_code, 401)
        call = dict(type="function_call", name="mobile_start_cooking", call_id="add", arguments=json.dumps({
            "body": {"user_id": self.b.id, "request_key": key(), "name": "Sauce",
                     "ingredients": [ingredient("butter", 50), ingredient("cheese", 150)]}}))
        reply = dict(type="message", role="assistant", content=[dict(type="output_text", text="Added both ingredients.")])

        def model(*args, **kwargs):
            transcript = kwargs["json"]["input"]
            if transcript[-1].get("type") == "function_call_output":
                self.assertEqual(json.loads(transcript[-1]["output"])["status"], 201)
                output = reply
            else:
                output = call
            response = Mock()
            response.json.return_value = dict(status="completed", output=[output])
            return response

        data = dict(user_id=self.b.id, turn_id=key(), text="I added 50 g of butter and 150 g of cheese")
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch("assistant_api.requests.post", side_effect=model):
            response = self.client.post("/assistant", json=data, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["changed"], ["start_cooking"])
        draft = self.open_drafts(self.b)[0]
        self.assertEqual(draft["cooking"]["ingredients"][1]["amount"], 150)

        update = dict(type="function_call", name="mobile_update_cooking", call_id="correct", arguments=json.dumps({
            "path": {"draft_id": draft["id"]}, "body": {"revision": draft["revision"],
                "ingredients": [ingredient("butter", 50), ingredient("cheese", 120)]}}))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch("assistant_api.requests.post") as provider:
            provider.side_effect = [Mock(**{"json.return_value": dict(status="completed", output=[update])}),
                                    Mock(**{"json.return_value": dict(status="completed", output=[reply])})]
            updated = self.client.post("/assistant", json=dict(data, text="Actually, make that 120 g of cheese.", turn_id=key()), headers=self.headers)
            self.assertEqual(updated.json["changed"], ["update_cooking"])
        self.assertEqual(self.open_drafts(self.b)[0]["cooking"]["ingredients"][1]["amount"], 120)
        self.assertEqual(Meal.query.count(), 0)
