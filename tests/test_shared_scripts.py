"""Some skills' scripts are copied into the Router. When a SkilLab-SKILLS checkout is there, a copy must be the same file."""
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ["meta/rate-limit-guardian", "security/pii-scrubber", "meta/drift-detector", "meta/cost-sentinel", "meta/hallucination-fix"]


@pytest.mark.parametrize("skill", SCRIPTS)
def test_same_file(skill):
    env = os.environ.get("SKILLAB_SKILLS_PATH")
    places = [Path(env)] if env else [ROOT.parent / f for f in ("skills", "SKILLS", "SkilLab-SKILLS")]
    name = skill.split("/")[1].replace("-", "_") + ".py"
    found = [f for p in places if (f := p / "skills/sentinel" / skill / "scripts" / name).is_file()]
    if not found:
        pytest.skip("no SkilLab-SKILLS checkout with this skill (set SKILLAB_SKILLS_PATH)")
    assert found[0].read_text(encoding="utf-8") == (ROOT / "src/skillab_router" / name).read_text(encoding="utf-8")
