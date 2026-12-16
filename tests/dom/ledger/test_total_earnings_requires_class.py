"""S3: a seat's earnings total names its class or refuses; it never sums across classes."""
import pytest

from app.routes.student import _get_total_earnings_for_seat


@pytest.mark.parametrize("class_id", [None, ""])
def test_total_earnings_without_a_class_is_refused(app, class_id):
    with pytest.raises(ValueError, match="class_id is required"):
        _get_total_earnings_for_seat(1, class_id=class_id)


def test_total_earnings_class_is_keyword_required():
    with pytest.raises(TypeError):
        _get_total_earnings_for_seat(1)
