def parse_auth(value):
    scheme, _, token = value.partition(" ")
    return token.lstrip(" ") if scheme.lower() == "bearer" else None
