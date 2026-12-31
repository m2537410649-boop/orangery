"""Detect repeated primitives in the actual survey training arrays, even under a different DXF name."""
from functools import lru_cache

import numpy as np
from holdout_guard import checked_drawings


def signatures(pts):
    # Canonicalize direction and round to tenths of a millimetre, matching training precision.
    arr = np.rint(np.asarray(pts, dtype=np.float32).astype(np.float64) * 10).astype(np.int64)
    return {min(row.tobytes(), row[::-1].tobytes()) for row in arr}


@lru_cache(maxsize=1)
def references():
    from dxf_predict import extract_dxf_primitives
    refs = {}
    for path in checked_drawings():
        data, _, _ = extract_dxf_primitives(path, unit='auto', scope='', region=None)
        sig = signatures(data['pts'][~data['dash']])
        if not sig:
            raise ValueError(f'独立检查图没有可用图元 {path}')
        check_overlap(sig, refs)
        refs[path] = sig
    return refs


def check_overlap(pool, refs=None):
    if not pool:
        raise ValueError('训练图元为空，不能验证独立性。')
    counts = {}
    for path, sig in (references() if refs is None else refs).items():
        shared = len(sig & pool)
        if shared / len(sig) >= 0.05:
            raise ValueError(f'{path} 有 {shared}/{len(sig)} 个图元重合，请检查重复收录。')
        counts[path] = (shared, len(sig))
    return counts
