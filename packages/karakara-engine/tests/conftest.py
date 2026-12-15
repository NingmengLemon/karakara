"""engine 测试的共用夹具；不加载真实模型，也不访问网络。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import pytest
from engine_support import ApiHelper, FakeServiceFactory, create_api
from fastapi.testclient import TestClient


@pytest.fixture
def factory() -> FakeServiceFactory:
    """每次用例一个干净的假服务工厂。"""
    return FakeServiceFactory()


@pytest.fixture
def api(tmp_path: Path, factory: FakeServiceFactory) -> Iterator[ApiHelper]:
    """带默认配置的 engine TestClient。"""
    client, helper = create_api(tmp_path, factory, max_active_jobs=8)
    with client:
        yield helper


@pytest.fixture
def make_api(
    tmp_path: Path,
    factory: FakeServiceFactory,
) -> Iterator[Callable[..., AbstractContextManager[ApiHelper]]]:
    """需要自定义 Settings 时用它：``with make_api(max_active_jobs=2) as api``。"""

    @contextmanager
    def build(**overrides: object) -> Iterator[ApiHelper]:
        overrides.setdefault("max_active_jobs", 8)
        client: TestClient
        client, helper = create_api(tmp_path, factory, **overrides)
        with client:
            yield helper

    yield build
