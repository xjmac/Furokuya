"""How often a count of files is reported."""

import pytest

from furokuya.types import file_progress


@pytest.mark.parametrize("total, lines", [(0, 0), (1, 1), (7, 7), (3260, 51), (100_000, 1000)])
def test_the_count_is_logged_often_enough_but_not_for_each_file(total, lines):
    logged = []
    count = file_progress(logged.append, "Copying", total)
    for done in range(1, total + 1):
        count(done)
    assert len(logged) == lines
    if total:
        assert (logged[-1].done, logged[-1].total) == (total, total)
        assert logged[-1] == f"Copying: {total} of {total} files"
