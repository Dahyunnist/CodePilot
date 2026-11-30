def consume(payload):
    return payload["results"], payload.get("nextCursor")
