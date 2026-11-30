def paginate(items, cursor, page_size):
    cursor = cursor or 1
    next_cursor = cursor + page_size if cursor + page_size < len(items) else 0
    return {"items": items[cursor:cursor + page_size], "nextCursor": next_cursor}
