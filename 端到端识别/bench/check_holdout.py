"""Two fixed, unlabelled real plans. Check data separation and run recognition, without scoring accuracy."""
import sys
from pathlib import Path

import numpy as np
from run_bench import AI_DIR, ROOT, run_hybrid

sys.path.insert(0, str(AI_DIR))
from survey_overlap import check_overlap, references, signatures


def main():
    pool = set()
    for name in ('train', 'human'):
        folder = AI_DIR / '数据/survey' / name
        shards = sorted(folder.glob('*.npz'))
        if not shards:
            raise ValueError(f'缺少训练数据 {folder}')
        for file in shards:
            with np.load(file, allow_pickle=False) as data:
                sig = signatures(data['pts'])
                if not sig:
                    raise ValueError(f'空训练数据 {file}')
                pool.update(sig)
    counts = check_overlap(pool)
    for path in references():
        shared, total = counts[path]
        result, trace = run_hybrid(path, 'auto', '')
        features = result.get('features') or []
        numbers = [sum(f.get('kind') == k for f in features) for k in ('room', 'window', 'door')]
        if 'arrays' not in trace or result.get('needsRegion') or min(numbers) == 0:
            raise ValueError(f'独立图识别不完整 {path}')
        print(f'[PASS] {path.relative_to(ROOT)} 训练图元重合 {shared}/{total}，房间/窗/门 {numbers}')
    print('未逐项人工标注，仅验证图元重合率与识别流程，不统计准确率。')


if __name__ == '__main__':
    main()
