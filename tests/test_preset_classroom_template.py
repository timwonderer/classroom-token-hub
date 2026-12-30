"""The preset database template (tests/conftest.py): classrooms set up through the real pages, cloned per test."""

import pytest

from app.models import ClassEconomy, ClassFeature, HallPassSettings, RentSettings
from app.utils.encryption import decrypt_totp
from tests.helpers.canonical_classroom import PRESET_FEATURES
from tests.helpers.classroom_initializer import initialize, initialize_as_student, initialize_as_teacher
from tests.helpers.passkey import enrolled_seed


@pytest.mark.preset_classroom
def test_preset_classroom_is_handed_back_with_features_and_settings(client, app):
    classroom = initialize_as_teacher("chemistry_p1", client, app)

    assert ClassEconomy.query.count() == 1
    assert ClassFeature.enabled_names_for_class(classroom.class_id) >= set(PRESET_FEATURES)
    assert RentSettings.query.filter_by(class_id=classroom.class_id).count() == 1
    assert HallPassSettings.query.filter_by(class_id=classroom.class_id).count() == 1
    assert client.get("/admin/rent-settings").status_code == 200


@pytest.mark.preset_classroom
def test_key_outside_the_preset_is_provisioned_beside_it_as_newly_created(app):
    classroom = initialize("chemistry_p1", app)
    other = initialize("biology_block_a", app)

    assert other.class_id != classroom.class_id
    assert ClassEconomy.query.count() == 2
    assert RentSettings.query.filter_by(class_id=other.class_id).count() == 0


@pytest.mark.preset_classroom
def test_preset_clone_is_fresh_for_each_test(app):
    # Runs after the test above, which left a second class in its database; this clone has none of it.
    initialize("chemistry_p1", app)

    assert ClassEconomy.query.count() == 1


@pytest.mark.preset_classroom
def test_student_signs_in_on_the_preset_classroom(client, app):
    initialize_as_student("chemistry_p1", client, app)

    assert client.get("/student/dashboard").status_code == 200


def test_unmarked_test_gets_a_newly_created_class_with_no_optional_settings(app):
    classroom = initialize("chemistry_p1", app)

    assert RentSettings.query.filter_by(class_id=classroom.class_id).count() == 0
    assert HallPassSettings.query.filter_by(class_id=classroom.class_id).count() == 0


def test_teacher_authenticator_key_is_the_one_the_enrollment_page_showed(client, app):
    # Provisioning read the key from the signup page and signed in with it; only this test reads storage.
    teacher = initialize_as_teacher("chemistry_p1", client, app).teacher_user

    assert enrolled_seed(teacher.id) == decrypt_totp(teacher.totp_secret_encrypted)
