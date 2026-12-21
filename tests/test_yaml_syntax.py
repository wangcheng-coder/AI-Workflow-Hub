import pytest
from fastapi.testclient import TestClient

from workflow_hub.api import create_app


@pytest.mark.parametrize("endpoint", ["/api/workflows/validate", "/api/workflows/dry-run", "/api/runs"])
def test_invalid_yaml_reports_location_as_client_error(endpoint):
    response = TestClient(create_app()).post(endpoint, json={"yaml": "name: broken\nnodes: [first\n"})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "Invalid YAML at line 3, column 1" == detail
