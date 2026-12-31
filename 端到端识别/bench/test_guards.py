"""Run without training, network access, or changes to project files."""
import contextlib
import io
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
import run_bench as bench

sys.path.insert(0, str(bench.AI_DIR))
import ai_trainer
from holdout_guard import checked_drawings
from survey_overlap import check_overlap, signatures


def test_empty():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        with patch.multiple(bench, DEV_SET=folder, BASELINE=folder/'baseline.json', RESULTS=folder), \
                patch.object(sys, 'argv', ['run_bench.py']), contextlib.redirect_stdout(io.StringIO()):
            assert bench.main() == 2
            (folder/'a.dxf').touch()
            (folder/'a.truth.json').touch()
            assert bench.main() == 2
            (folder/'baseline.json').write_text('{"a":{},"b":{}}')
            assert bench.main() == 2
            assert not (folder/'latest.json').exists()


def test_reserved():
    with tempfile.TemporaryDirectory() as tmp, patch.object(ai_trainer, 'CORR_DIR', Path(tmp)):
        for path in checked_drawings():
            try:
                ai_trainer.save_sample('renamed.dxf', path.read_bytes(), {})
            except ValueError as err:
                assert '独立检查' in str(err)
            else:
                raise AssertionError('renamed holdout accepted')
        assert not list(Path(tmp).iterdir())
    pts = np.arange(32).reshape(4, 4, 2)
    assert signatures(pts) == signatures(pts[:, ::-1])
    try:
        check_overlap(signatures(pts), {'copy': signatures(pts)})
    except ValueError as err:
        assert '重合' in str(err)
    else:
        raise AssertionError('overlap accepted')


if __name__ == '__main__':
    test_empty()
    test_reserved()
    print('[PASS] empty input, missing baseline/sample, renamed holdout, reversed duplicate')
