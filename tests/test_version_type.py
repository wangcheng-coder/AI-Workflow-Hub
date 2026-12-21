import pytest
from fastapi.testclient import TestClient

from workflow_hub.api import create_app


@pytest.mark.parametrize(("version", "status"), [("true", 400), ("1.0", 400), ("1", 200)])
def test_schema_version_requires_integer(version, status):
    source = f"name: demo\nversion: {version}\nnodes:\n  - {{id: s, type: start}}\n  - {{id: e, type: end}}\n"
    assert TestClient(create_app()).post("/api/workflows/validate", json={"yaml": source}).status_code == status
