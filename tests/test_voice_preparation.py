"""Include isolated Roadmap 07 candidate tests in the common discovery suite.

No model downloads, microphone or speaker hardware are required. Tk widget
tests use the actual GUI toolkit; missing GUI support is not an acceptance pass.
"""
import importlib
from pathlib import Path
import sys
import unittest


def load_tests(loader, tests, pattern):
    test_dir = Path(__file__).resolve().parent / "voice_runtime"
    candidate_dir = str(Path(__file__).resolve().parents[1] / "scripts" / "voice_preparation")
    names = (
        "test_voice_contract_candidate",
        "test_conversation_view_candidate",
        "test_live_device_probe",
        "test_voice_probe",
        "check_request_boundary",
    )
    suite = unittest.TestSuite()
    sys.path[:0] = [str(test_dir), candidate_dir]
    try:
        for name in names:
            module = importlib.import_module(name)
            if Path(module.__file__).resolve().parent != test_dir:
                raise ImportError("wrong voice preparation test source")
            suite.addTests(loader.loadTestsFromModule(module))
    finally:
        sys.path.remove(str(test_dir))
        sys.path.remove(candidate_dir)
    return suite
