def query(params):
    from urllib.parse import urlencode

    return urlencode(params, doseq=True)
