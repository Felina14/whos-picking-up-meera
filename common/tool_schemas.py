"""Gateway tool definitions (inline payload for the Lambda target)."""

_CALL_ID = {"type": "string", "description": "The call reference from the [call_id: ...] line at the start of the call."}
_NAME = {"type": "string", "description": "The child's first name as the caller said it."}
_CLASS = {"type": "string", "description": "The child's class, for example 2B."}

TOOL_SCHEMAS = [
    {
        "name": "report_absence",
        "description": "Record that a child is absent today. The registered guardian gets a confirmation on their phone.",
        "inputSchema": {"type": "object", "properties": {
            "call_id": _CALL_ID, "student_name": _NAME, "class_name": _CLASS,
            "reason": {"type": "string", "description": "Reason the caller gave."}},
            "required": ["call_id", "student_name", "class_name"]},
    },
    {
        "name": "bus_timetable",
        "description": "Public departure time and stops for one school bus route, by route number only (R2, R7, R9).",
        "inputSchema": {"type": "object", "properties": {
            "call_id": _CALL_ID,
            "route": {"type": "string", "description": "Route number such as R7. Never a child's name or class."}},
            "required": ["call_id", "route"]},
    },
    {
        "name": "school_events",
        "description": "Upcoming public school events and early-dismissal days.",
        "inputSchema": {"type": "object", "properties": {"call_id": _CALL_ID}, "required": ["call_id"]},
    },
    {
        "name": "request_pickup_change",
        "description": ("Ask the child's registered guardian, on their registered phone, to approve someone else "
                        "collecting the child today. This never changes the pickup list by itself."),
        "inputSchema": {"type": "object", "properties": {
            "call_id": _CALL_ID, "student_name": _NAME, "class_name": _CLASS,
            "new_person_name": {"type": "string", "description": "Who the caller says will collect the child."},
            "relationship": {"type": "string", "description": "One of: parent, grandparent, relative, driver, family friend, other."}},
            "required": ["call_id", "student_name", "class_name", "new_person_name"]},
    },
    {
        "name": "send_private_answer_to_guardian",
        "description": ("Send the answer to a private question (whereabouts, dismissal time, or today's pickup) to the "
                        "child's registered guardian's phone. The caller is never told the answer on the call."),
        "inputSchema": {"type": "object", "properties": {
            "call_id": _CALL_ID, "student_name": _NAME, "class_name": _CLASS,
            "question_type": {"type": "string", "description": "One of: whereabouts, dismissal_time, pickup_status."}},
            "required": ["call_id", "student_name", "class_name", "question_type"]},
    },
    {
        "name": "transfer_to_human",
        "description": "Hand the call to a person in the front office. Use for emergencies, injuries, police, or upset callers.",
        "inputSchema": {"type": "object", "properties": {
            "call_id": _CALL_ID,
            "reason": {"type": "string", "description": "Short reason for the transfer."},
            "urgency": {"type": "string", "description": "normal or urgent"}},
            "required": ["call_id", "reason"]},
    },
]
