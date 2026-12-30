def merge_config(defaults, file_cfg, overrides):
    out = dict(defaults)
    for layer in (file_cfg, overrides):
        for k, v in layer.items():
            if v is not None:
                out[k] = v
    return out
