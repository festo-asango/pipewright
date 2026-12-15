import pytest

from pipewright.core.errors import DuplicateError, NotFoundError
from pipewright.core.schema import Schema
from pipewright.catalog.database import CatalogDatabase
from pipewright.catalog.datasets import DatasetStore


@pytest.fixture
def store():
    db = CatalogDatabase()
    yield DatasetStore(db)
    db.close()


def test_register_and_get(store):
    schema = Schema.of(id="int", amount="float")
    store.register("sales", location="data/sales.csv", format="csv", schema=schema, tags=["Finance"], owner="ana")
    record = store.get("sales")
    assert record.schema == schema
    assert record.tags == ("finance",)
    assert record.location == "data/sales.csv"


def test_duplicates_and_missing(store):
    store.register("customers")
    with pytest.raises(DuplicateError):
        store.register("customers")
    with pytest.raises(NotFoundError, match="did you mean 'customers'"):
        store.get("custmers")


def test_list_filters(store):
    store.register("sales_raw", owner="ana", tags=["finance"])
    store.register("sales_clean", owner="ana")
    store.register("web_logs", owner="bob", tags=["finance"])
    assert [r.name for r in store.list()] == ["sales_clean", "sales_raw", "web_logs"]
    assert [r.name for r in store.list(owner="ana", tag="finance")] == ["sales_raw"]
