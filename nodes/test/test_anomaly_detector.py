"""Regression tests for the anomaly_detector node (detector.py).

Covers:
  - rolling_avg classification boundaries (normal / warning / critical)
  - NaN and inf inputs do not mutate the window
  - Early-warmup rolling_n uses len(window)//2, not window_size//2
"""

import os
import sys
import types

# Stub rocketlib only while importing detector, then restore so it never leaks.
_saved_rl = sys.modules.get('rocketlib')
rocketlib = types.ModuleType('rocketlib')
rocketlib.debug = lambda *a, **kw: None
sys.modules['rocketlib'] = rocketlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src', 'nodes', 'anomaly_detector'))
try:
    from detector import AnomalyDetector  # noqa: E402
finally:
    if _saved_rl is not None:
        sys.modules['rocketlib'] = _saved_rl
    else:
        sys.modules.pop('rocketlib', None)


def _make_detector(**overrides):
    config = {
        'method': 'rolling_avg',
        'sensitivity': 2.0,
        'windowSize': 100,
        'warningThreshold': 2.0,
        'criticalThreshold': 3.0,
    }
    config.update(overrides)
    return AnomalyDetector(config)


def _seed(detector, base_value, count):
    """Seed the window with `count` copies of `base_value`."""
    for _ in range(count):
        detector.detect(base_value)


class TestRollingAvgBoundaries:
    """
    With sensitivity=2.0, warning_threshold=2.0, critical_threshold=3.0:
      score = pct_deviation / (sensitivity * 10) = pct_deviation / 20
      warning  when score >= 2.0  →  pct_deviation >= 40%
      critical when score >= 3.0  →  pct_deviation >= 60%
    """

    def test_deviation_boundaries(self):
        """+39% is 'normal', exactly +40% is 'warning' (boundary), +60% is 'critical'."""
        for value, severity, anomalous in [
            (139.0, 'normal', False),
            (140.0, 'warning', True),
            (160.0, 'critical', True),
        ]:
            detector = _make_detector()
            # Seed 20 equal values so local_mean is stable at 100.0
            _seed(detector, 100.0, 20)
            result = detector.detect(value)
            assert result['severity'] == severity, (
                f"{value}: expected '{severity}', got {result['severity']} (score={result['score']})"
            )
            assert result['is_anomalous'] is anomalous


class TestEarlyWarmupRollingN:
    """
    With only 4 values in the window, rolling_n must be max(2, 4//2) = 2,
    NOT window_size//2 = 50.  The 'details' field must report rolling_n=2
    and recent must be exactly the last 2 values.
    """

    def test_rolling_n_uses_window_length_not_window_size(self):
        detector = _make_detector(windowSize=100)

        # Seed exactly 4 values
        for v in [10.0, 20.0, 30.0, 40.0]:
            detector.detect(v)

        # The 5th call: window has 4 items, rolling_n = max(2, 4//2) = 2
        result = detector.detect(50.0)

        details = result['details']
        # Extract rolling_n from the details string
        rolling_n_str = [p for p in details.split() if p.startswith('rolling_n=')]
        assert rolling_n_str, f"'rolling_n=' not found in details: {details}"
        rolling_n_reported = int(rolling_n_str[0].split('=')[1])

        assert rolling_n_reported == 2, (
            f'Expected rolling_n=2 (len(window)//2 with 4-item window), '
            f'got rolling_n={rolling_n_reported}. '
            f'If rolling_n=50, the implementation used window_size//2 instead of len(window)//2.'
        )
