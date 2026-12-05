from datetime import datetime
from pathlib import Path

import pytest

from jobassist.profile import load_profile

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
TODAY = datetime(2026, 12, 4)


@pytest.fixture(scope="session")
def profile():
    return load_profile(ROOT / "data" / "profile.example.yaml")


@pytest.fixture(scope="session")
def held_profile(tmp_path_factory):
    """The sample profile with one skill and one project put back on hold, to test the gates."""
    import yaml

    raw = yaml.safe_load((ROOT / "data" / "profile.example.yaml").read_text())
    for sk in raw["skills"]:
        if sk["id"] == "skill.java":
            sk["needs_confirmation"] = True
    for pr in raw["projects"]:
        if pr["id"] == "proj.netdesign":
            pr["status"] = "draft_needs_approval"
    path = tmp_path_factory.mktemp("held") / "profile.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False))
    return load_profile(path)


@pytest.fixture
def fixtures_dir():
    return FIXTURES
