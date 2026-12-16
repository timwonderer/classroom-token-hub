"""S3: the ledger idempotency module offers no lookup whose class filter is optional.

get_idempotent_transaction filtered by class only when one was passed; idempotency
keys are not unique across classes, so an omitted class could return another
class's transaction. It had no callers and was removed rather than repaired.
"""
import app.utils.transaction_idempotency as transaction_idempotency


def test_optional_class_idempotent_lookup_is_gone():
    assert not hasattr(transaction_idempotency, "get_idempotent_transaction")
