import pytest
from fastapi.testclient import TestClient

from workflow_hub.api import create_app


@pytest.mark.parametrize(("name", "status"), [("[orders]", 400), ("{team: orders}", 400), ("42", 400), ('"42"', 200)])
def test_validate_workflow_name_is_text(name, status):
    yaml = f"name: {name}\nversion: 1\nnodes:\n  - {{id: s, type: start}}\n  - {{id: e, type: end}}\n"
    response = TestClient(create_app()).post("/api/workflows/validate", json={"yaml": yaml})
    assert response.status_code == status
