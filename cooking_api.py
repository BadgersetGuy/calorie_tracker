"""Collect measured ingredients before interpreting a dish with the meal analysis engine."""
import json
import uuid

from flask import jsonify, request
from sqlalchemy import update

import analysis_engine as engine


def register_cooking_routes(api, db, Draft, Cooking, body, user, text, draft_data, perform):
    def ingredients(values):
        if not isinstance(values, list) or len(values) > 40:
            raise ValueError("A dish can have up to 40 ingredients")
        result = []
        for value in values:
            if not isinstance(value, dict):
                raise ValueError("Each ingredient needs a name, amount and unit")
            name = text(value.get("name", ""), 120)
            unit = text(value.get("unit", ""), 32)
            amount = value.get("amount")
            if not name or (amount is not None and not unit):
                raise ValueError("Include an ingredient name and a unit for each known amount")
            result.append(dict(name=name, unit=unit,
                amount=None if amount is None else engine.positive(amount, "Amount", False, 20000)))
        return result

    def find(draft_id):
        draft = db.session.get(Draft, draft_id)
        if not draft or not db.session.get(Cooking, draft_id):
            raise ValueError("Open cooking draft was not found")
        return draft

    def can_change(draft, data):
        return not draft.saved_meal_id and type(data.get("revision")) is int and data["revision"] == draft.revision

    def write(draft, context, result):
        changed = db.session.execute(update(Draft).where(Draft.id == draft.id,
            Draft.revision == draft.revision, Draft.saved_meal_id.is_(None)).values(
            context=json.dumps(context), result=json.dumps(result), revision=draft.revision + 1))
        if changed.rowcount != 1:
            db.session.rollback()
            return False
        return True

    def conflict():
        return jsonify(error="This dish changed or was saved. Reload the draft before trying again."), 409

    @api.get("/cooking")
    def list_cooking():
        profile = user(request.args.get("user_id"))
        drafts = Draft.query.join(Cooking, Cooking.draft_id == Draft.id).filter(
            Draft.user_id == profile.id, Draft.saved_meal_id.is_(None)).order_by(
            Draft.created_at.desc(), Draft.id.desc()).limit(30)
        return jsonify(drafts=[draft_data(draft) for draft in drafts])

    @api.post("/cooking")
    def start_cooking():
        data = body()
        profile = user(data.get("user_id"))
        try:
            identifier = str(uuid.UUID(text(data.get("request_key", ""), 36)))
        except ValueError:
            raise ValueError("A unique cooking request key is required") from None
        name = text(data.get("name", ""), 120) or "Untitled dish"
        cooking = dict(name=name, ingredients=ingredients(data.get("ingredients", [])))
        signature = engine.fingerprint(cooking, None)
        existing = db.session.get(Draft, identifier)
        if existing:
            if (existing.user_id != profile.id or not db.session.get(Cooking, identifier)
                    or json.loads(existing.context).get("cooking_signature") != signature):
                return jsonify(error="This request key has already been used"), 409
            return jsonify(draft_data(existing))
        context = dict(cooking=cooking, cooking_signature=signature, conversation=[], previous=None)
        draft = Draft(id=identifier, user_id=profile.id, context=json.dumps(context),
                      result=json.dumps(dict(status="collecting")))
        db.session.add(draft)
        db.session.flush()
        db.session.add(Cooking(draft_id=identifier))
        db.session.commit()
        return jsonify(draft_data(draft)), 201

    @api.put("/cooking/<draft_id>")
    def update_cooking(draft_id):
        data = body()
        draft = find(draft_id)
        if not can_change(draft, data):
            return conflict()
        context = json.loads(draft.context)
        updated = dict(context["cooking"])
        if "name" in data:
            updated["name"] = text(data["name"], 120) or "Untitled dish"
        if "ingredients" in data:
            updated["ingredients"] = ingredients(data["ingredients"])
        if updated == context["cooking"]:
            return jsonify(draft_data(draft))
        context.update(cooking=updated, conversation=[], previous=None)
        if not write(draft, context, dict(status="collecting")):
            return conflict()
        db.session.commit()
        return jsonify(draft_data(draft))

    @api.post("/cooking/<draft_id>/finish")
    def finish_cooking(draft_id):
        draft = find(draft_id)
        if not can_change(draft, body()):
            return conflict()
        context = json.loads(draft.context)
        if not context["cooking"]["ingredients"]:
            raise ValueError("Add at least one ingredient first")
        if json.loads(draft.result)["status"] != "collecting":
            return jsonify(draft_data(draft))
        try:
            result = perform(context, None)
        except RuntimeError as error:
            return jsonify(error=str(error)), 502
        if not write(draft, context, result):
            return conflict()
        db.session.commit()
        return jsonify(draft_data(draft))

    @api.delete("/cooking/<draft_id>")
    def discard_cooking(draft_id):
        data = body()
        draft = find(draft_id)
        if not can_change(draft, data):
            return conflict()
        if not write(draft, json.loads(draft.context), dict(status="discarded")):
            return conflict()
        db.session.delete(db.session.get(Cooking, draft_id))
        db.session.commit()
        return jsonify(success=True)
