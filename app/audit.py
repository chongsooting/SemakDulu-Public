import hashlib
import json

from .database import now


GENESIS = "0" * 64
EVENT_FIELDS = ("id", "actor_id", "action", "entity_id", "details", "timestamp", "previous_hash")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def event_hash(event):
    return hashlib.sha256(canonical({key: event[key] for key in EVENT_FIELDS}).encode()).hexdigest()


def append_event(db, actor, action, entity_id, **details):
    tail = db.execute("SELECT id, event_hash FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()
    event = {
        "id": tail["id"] + 1 if tail else 1, "actor_id": actor, "action": action,
        "entity_id": entity_id, "details": details, "timestamp": now(),
        "previous_hash": tail["event_hash"] if tail else GENESIS,
    }
    db.execute(
        """INSERT INTO audit_logs (id, actor_id, action, entity_id, details_json, timestamp, previous_hash, event_hash)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (event["id"], actor, action, entity_id, canonical(details), event["timestamp"],
         event["previous_hash"], event_hash(event)),
    )


def events(db):
    for row in db.execute("SELECT * FROM audit_logs ORDER BY id"):
        event = dict(row)
        event["details"] = json.loads(event.pop("details_json"))
        yield event


def verify_chain(db):
    previous = GENESIS
    try:
        for expected_id, event in enumerate(events(db), start=1):
            if (event["id"] != expected_id or event["previous_hash"] != previous
                    or event["event_hash"] != event_hash(event)):
                return False
            previous = event["event_hash"]
    except (ValueError, TypeError):
        return False
    return True
