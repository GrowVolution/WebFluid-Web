from pathlib import Path
import subprocess, sys

import pytest


SUITES = Path(__file__).resolve().parent
ADDITIVES = SUITES.parents[1] / "additives"


@pytest.mark.parametrize("suite", sorted({path.parent for path in SUITES.glob("*/test_*_integration.py")}),
                         ids=lambda path: path.name)
def test_additive_integration(suite):
    harness = ADDITIVES / suite.name / "tests"
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "conftest",
         "-c", str(harness / "pytest.ini"), "--confcutdir", str(suite), str(suite)],
        cwd=harness, check=True,
    )
