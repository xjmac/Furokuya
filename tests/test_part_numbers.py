"""Part numbers of a title: which numbers count one, and which belong to the name."""

import pytest

from vnpatchmanager.utils import extract_part_numbers


@pytest.mark.parametrize("title, parts", [
    ("Sample VN Vol.2", {2}),
    ("Sample VN Vol. 5.5", {5.5}),
    ("Sample_VN_Vol_02", {2}),
    ("Sample VN Vol2", {2}),
    ("Sample VN Part-3", {3}),
    ("Sample VN Vol. II", {2}),
    ("Sample VN Vol. 1 & 2", {1, 2}),
    ("Sample VN Vol. 1-3", {1, 2, 3}),
    ("Sample VN Episode 4 - 18+ DLC", {4}),
    ("Sample VN 2", {2}),
    ("Sample VN 02", {2}),
    ("Sample VN 2.5", {2.5}),
    ("Sample VN 2: The Subtitle", {2}),
    ("Sample VN 2 - 18+ Patch", {2}),
    ("Sample VN III", {3}),
    ("Sample VN II ~Subtitle~", {2}),
    ("Sample VN 2 Vol. 3", {2, 3}),
])
def test_numbers_that_count_a_part(title, parts):
    assert extract_part_numbers(title) == parts


@pytest.mark.parametrize("title", [
    "", "Sample 2000", "Sample 18", "Sample VN 18+", "Sample VN R-18", "2", "Sample X", "You and I",
    "Sample VN 1.02", "Sample VN v1.2", "24 Samples", "Sample 2 Go", "Chi", "Sample Partix",
])
def test_numbers_that_belong_to_the_name(title):
    assert extract_part_numbers(title) == set()
