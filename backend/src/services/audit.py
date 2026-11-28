from datetime import datetime, timezone


def utc_stamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')

from src.models.audit import Audit


def record(session, action, object_id, actor_id=None):
    session.add(Audit(action=action, object_id=object_id, actor_id=actor_id, created_at=utc_stamp()))
