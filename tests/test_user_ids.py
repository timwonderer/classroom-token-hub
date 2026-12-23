"""Canonical users.id parsing at ingress."""

import pytest

from app.utils.user_ids import parse_user_id


UID = "7a1c2e4b-9d3f-4c8a-b6e2-1f0d9c8b7a65"


@pytest.mark.parametrize("value", [3, "3", "user_3", "", None, "not-a-uuid", True, 3.0])
def test_values_that_are_not_uuids_name_no_principal(value):
    assert parse_user_id(value) is None


def test_a_uuid_is_returned_in_canonical_form():
    assert parse_user_id(UID.upper()) == UID
