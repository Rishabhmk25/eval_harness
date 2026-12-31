def query(params):
    return "&".join(f"{k}={v}" for k, v in params.items())
