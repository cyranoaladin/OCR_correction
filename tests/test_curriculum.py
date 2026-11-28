from atelier.curriculum import select
from atelier.school import PROFILES


def test_effective_years_staggered_for_mathematics():
    assert select(PROFILES[0], "2025-2026")["id"] == "math-1-2019"
    assert select(PROFILES[0], "2026-2027")["id"] == "math-1-2026"
    assert select(PROFILES[1], "2026-2027")["id"] == "math-t-2020"
    assert select(PROFILES[1], "2027-2028")["id"] == "math-t-2027"
