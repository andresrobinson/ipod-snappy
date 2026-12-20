"""Keep tests away from real per-device host state under local/."""
import tempfile

import likes_baseline

likes_baseline.DEFAULT_DIR = tempfile.mkdtemp(prefix='likes-baseline-test-')
