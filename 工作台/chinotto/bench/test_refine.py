"""Small invariants for automatic routing adjustments."""
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from chinotto import refine


def main():
    clean = dict(clashes=[], space_issues=[], network_issues=[], support_issues=[], slope_issues=[], bend_issues=[])
    bad = dict(clean, bend_issues=[dict(pipe='a', kind='short', p=[1, 0, 1])])
    assert refine.better(bad, clean)
    assert not refine.better(bad, bad)
    assert not refine.better(bad, dict(clean, clashes=[dict(pipes=['a', 'b'])]))
    assert not refine.better(bad, dict(clean, network_issues=[dict(pipe='a')]))
    points = [[0, 0, 1], [1, 0, 1], [1, .005, 1], [2, .005, 1]]
    assert refine._score(points, [], 20)
    assert refine._keeps(points, [[.5, 0, 1]])
    assert not refine._keeps(points, [[.5, .5, 1]])
    pipe = dict(id='a', target_terminal='T1', points=points, status='chinotto')
    info = dict(elements=[], taps=[], user_routes=['T1'])
    scene = dict(terminals=[])
    with patch.object(refine, 'Layering'), patch.object(refine, 'adjust') as adjust:
        assert not refine.improve([pipe], info, scene, bad)
        adjust.assert_not_called()
    print('[PASS] manual water pipes and tees protected, reject exchanges between defect categories')


if __name__ == '__main__':
    main()
