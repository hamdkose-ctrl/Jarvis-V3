"""Hosted diagnostic only: run the original codec fixture suite in AppContainer."""
from functools import partial
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import test_codec_process


def main():
    profile, root = sys.argv[1:]
    options = {"appcontainer_profile": profile, "approved_root": Path(root)}

    class AppContainerCodecTests(test_codec_process.CodecProcessTests):
        def setUp(self):
            super().setUp()
            self.options.update(options)

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(AppContainerCodecTests)
    with patch.object(test_codec_process, "probe_raster",
                      partial(test_codec_process.probe_raster, **options)):
        outcome = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if outcome.wasSuccessful() and outcome.testsRun == 3 and not outcome.skipped else 1


if __name__ == "__main__":
    raise SystemExit(main())
