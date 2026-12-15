"""元信息与 OpenAPI 的接口形状。"""

from __future__ import annotations

from importlib.metadata import version
from pathlib import Path

from engine_support import ApiHelper, FakeServiceFactory, create_api
from karakara_engine import __version__
from karakara_engine.engine_manifest import load_engine_manifest


def test_health(api: ApiHelper) -> None:
    response = api.client.get("/v1/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": __version__,
        "pool": {"instances": 0, "busy": 0, "waiting": 0},
    }


def test_version(api: ApiHelper) -> None:
    body = api.client.get("/v1/version").json()

    assert body == {
        "name": "karakara-engine",
        "version": __version__,
        "api_version": "v1",
    }


def test_engine_manifest_matches_file(api: ApiHelper) -> None:
    response = api.client.get("/v1/engine_manifest")

    assert response.status_code == 200
    body = response.json()
    manifest = load_engine_manifest()
    assert body == manifest.model_dump()
    assert body["api_version"] == "v1"
    assert body["port"] == 8790
    assert "align" in body["capabilities"]
    assert "separate" in body["capabilities"]
    assert body["defaults"]["aligner_backend"] == "hfa"


def test_engine_manifest_reports_runtime_settings(tmp_path: Path) -> None:
    client, _api = create_api(
        tmp_path,
        FakeServiceFactory(),
        port=9001,
        concurrency=3,
        job_ttl_s=60,
    )
    with client:
        body = client.get("/v1/engine_manifest").json()

    assert body["port"] == 9001
    assert body["defaults"]["concurrency"] == 3
    assert body["defaults"]["job_ttl_s"] == 60


def test_manifest_version_matches_package_metadata() -> None:
    """manifest、包元数据与 ``__version__`` 不能各自漂移。"""
    manifest = load_engine_manifest()

    assert manifest.version == __version__
    assert manifest.version == version("karakara-engine")


def test_openapi_exposes_align_and_job_paths(api: ApiHelper) -> None:
    response = api.client.get("/openapi.json")

    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/v1/health" in paths
    assert "/v1/engine_manifest" in paths
    assert "/v1/align" in paths
    assert "/v1/separate" in paths
    assert "/v1/jobs/{job_id}" in paths
    assert "/v1/jobs/{job_id}/events" in paths
    assert "/v1/jobs/{job_id}/cancel" in paths
    assert "/v1/jobs/{job_id}/result" in paths
    assert "/v1/jobs/{job_id}/artifacts/{name}" in paths


def test_unknown_route_uses_error_shape(api: ApiHelper) -> None:
    response = api.client.get("/v1/does-not-exist")

    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "not_found"
    for key in ("code", "message", "detail", "remediation"):
        assert key in body
