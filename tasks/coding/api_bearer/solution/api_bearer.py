def parse_auth(value):
    import re

    match = re.fullmatch(r"Bearer +([a-z0-9._~+/-]+=*)", value, re.ASCII | re.I)
    return match[1] if match else None
