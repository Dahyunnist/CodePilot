def parse_config(text):
    result = {}
    for line in text.splitlines():
        line = line.strip()
        if not line and text:
            continue
        key, value = line.split('=', 1)
        result[key.strip()] = value.strip()
    return result
