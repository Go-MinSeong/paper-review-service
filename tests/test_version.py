import re
from pathlib import Path

import paper_review


def test_package_metadata_matches_runtime_version():
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    metadata = re.search(r'^version = "([^"]+)"$', pyproject.read_text(), re.MULTILINE)
    assert metadata
    assert metadata.group(1) == paper_review.__version__
