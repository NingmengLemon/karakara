from __future__ import annotations

import pytest
from karakara_engine.config import Settings
from karakara_engine.jobs import runner
from karakara_engine.schemas import AlignOptionsModel


class _FakeSeparator:
    def __init__(self) -> None:
        self.closed = False
        self.usable = True

    def close(self) -> None:
        self.closed = True
        self.usable = False


class _FakeAligner:
    def __init__(self, **_kwargs: object) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def test_default_factory_reuses_separators_and_closes_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[_FakeSeparator] = []

    def fake_build_separator(*_args: object, **_kwargs: object) -> _FakeSeparator:
        separator = _FakeSeparator()
        created.append(separator)
        return separator

    monkeypatch.setattr(runner, "build_separator", fake_build_separator)
    monkeypatch.setattr(runner, "HttpAligner", _FakeAligner)
    factory = runner.build_default_service_factory(Settings())
    options = AlignOptionsModel()

    first = factory(options)
    first.close()
    second = factory(options)
    second.close()

    assert len(created) == 1
    assert not created[0].closed

    close = getattr(factory, "close", None)
    assert callable(close)
    close()
    assert created[0].closed


def test_default_factory_rebuilds_a_closed_separator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[_FakeSeparator] = []

    def fake_build_separator(*_args: object, **_kwargs: object) -> _FakeSeparator:
        separator = _FakeSeparator()
        created.append(separator)
        return separator

    monkeypatch.setattr(runner, "build_separator", fake_build_separator)
    monkeypatch.setattr(runner, "HttpAligner", _FakeAligner)
    factory = runner.build_default_service_factory(Settings())

    factory(AlignOptionsModel())
    created[0].close()
    second = factory(AlignOptionsModel())
    second.close()

    assert len(created) == 2
    assert created[1] is not created[0]


def test_concurrent_factory_gives_each_job_its_own_separator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[_FakeSeparator] = []

    def fake_build_separator(*_args: object, **_kwargs: object) -> _FakeSeparator:
        separator = _FakeSeparator()
        created.append(separator)
        return separator

    monkeypatch.setattr(runner, "build_separator", fake_build_separator)
    monkeypatch.setattr(runner, "HttpAligner", _FakeAligner)
    factory = runner.build_default_service_factory(Settings(concurrency=2))

    first = factory(AlignOptionsModel())
    second = factory(AlignOptionsModel())
    first.close()
    second.close()

    assert len(created) == 2
    assert all(separator.closed for separator in created)


def test_default_factory_passes_explicit_separator_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[tuple[tuple[object, ...], object]] = []

    def fake_build_separator(*args: object, **kwargs: object) -> _FakeSeparator:
        recorded.append((args, kwargs.get("command")))
        return _FakeSeparator()

    monkeypatch.setattr(runner, "build_separator", fake_build_separator)
    monkeypatch.setattr(runner, "HttpAligner", _FakeAligner)
    factory = runner.build_default_service_factory(
        Settings(separator_cmd=("fake-worker", "--flag"))
    )

    factory(AlignOptionsModel()).close()

    assert recorded == [(("demucs",), ["fake-worker", "--flag"])]


def test_default_factory_uses_a_separator_per_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[_FakeSeparator] = []

    def fake_build_separator(*_args: object, **_kwargs: object) -> _FakeSeparator:
        separator = _FakeSeparator()
        created.append(separator)
        return separator

    monkeypatch.setattr(runner, "build_separator", fake_build_separator)
    monkeypatch.setattr(runner, "HttpAligner", _FakeAligner)
    factory = runner.build_default_service_factory(Settings())

    first = factory(AlignOptionsModel(separator_model="one.onnx"))
    second = factory(AlignOptionsModel(separator_model="two.onnx"))
    first.close()
    second.close()

    assert len(created) == 2
    close = getattr(factory, "close", None)
    assert callable(close)
    close()
    assert all(separator.closed for separator in created)
