"""CivicSync — append-oriented operational audit service."""

import json
import logging
from flask import g, has_request_context, request

logger = logging.getLogger("civicsync.audit")


def record_audit_event(
    cur,
    *,
    actor_type,
    actor_id,
    actor_name,
    action,
    entity_type,
    entity_id,
    prev_value=None,
    new_value=None,
    reason=None,
):
    """Append an operational audit record. No update or delete endpoints exist."""
    req_id = getattr(g, "request_id", None) if has_request_context() else None
    ip = request.remote_addr if has_request_context() else None
    try:
        cur.execute(
            """INSERT INTO audit_events
               (request_id, actor_type, actor_id, actor_name, action,
                entity_type, entity_id, prev_value_json, new_value_json, reason, ip_address)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                req_id,
                actor_type,
                actor_id,
                (actor_name or "")[:150] or None,
                action[:80],
                entity_type[:50],
                str(entity_id)[:64],
                json.dumps(prev_value, default=str) if prev_value is not None else None,
                json.dumps(new_value, default=str) if new_value is not None else None,
                reason,
                ip,
            ),
        )
    except Exception:
        logger.exception("Failed to write audit event %s on %s:%s", action, entity_type, entity_id)
