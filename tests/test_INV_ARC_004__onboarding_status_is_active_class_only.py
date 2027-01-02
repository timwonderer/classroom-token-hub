"""INV-ARC-004 §V.1: onboarding status answers for the active class, not the teacher's classes."""
from __future__ import annotations

from tests.helpers.class_request import class_request
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher


def test_INV_ARC_004__personalization_ignores_the_teachers_other_classes(app, client):
    initialize("ap_csp_p3", app)  # teacher_alice's other class, which has a name
    classroom = initialize_as_teacher("chemistry_p1", client, app)

    named = client.get("/admin/onboarding/status").get_json()
    assert named["completion"]["personalization"] is True

    # Blank the active class's name through the real settings page.
    response = class_request(client, classroom.class_id).post(
        "/admin/customizations", data={"class_display_name": "", "class_section": ""})
    assert response.status_code == 302

    unnamed = client.get("/admin/onboarding/status").get_json()
    assert unnamed["status"] == "success"
    assert unnamed["completion"]["personalization"] is False
