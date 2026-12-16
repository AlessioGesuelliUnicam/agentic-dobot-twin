"""common/raise_cf_limit.py, called by start.sh at every start: the limit of calculated fields per entity is only
raised (16 Dec 2026: a first start interrupted after the creation of the database left it at 5)."""
import pytest

from raise_cf_limit import needs_raising


@pytest.mark.parametrize("current, raise_it", [(5, True), (9, True), (10, False), (20, False), (0, False), ("5", True)])
def test_the_limit_is_only_raised(current, raise_it):
    assert needs_raising(current, 10) is raise_it
