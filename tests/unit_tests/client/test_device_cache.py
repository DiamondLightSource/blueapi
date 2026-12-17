from unittest.mock import MagicMock, Mock

import pytest

from blueapi.client.device_cache import DeviceCache, DeviceRef
from blueapi.service.model import DeviceModel, DeviceResponse


def test_device_cache_ignores_underscores():
    rest = Mock()
    rest.get_devices.return_value = DeviceResponse(
        devices=[
            DeviceModel(name="_ignored", protocols=[]),
        ]
    )
    cache = DeviceCache(rest)
    with pytest.raises(AttributeError, match="_ignored"):
        _ = cache._ignored

    rest.get_devices.reset_mock()
    with pytest.raises(AttributeError, match="_anything"):
        _ = cache._anything
    rest.get_device.assert_not_called()


def test_devices_are_cached(mock_rest):
    cache = DeviceCache(mock_rest)
    _ = cache.foo
    mock_rest.get_device.assert_not_called()
    _ = cache["foo"]
    mock_rest.get_device.assert_not_called()


def test_device_cache_repr(client):
    assert repr(client.devices) == "DeviceCache(2 devices)"


def test_device_keeps_name_shared_with_child():
    readback = DeviceModel(name="my_axis", protocols=[])
    axis = DeviceModel(
        name="my_axis", protocols=[], children={"user_readback": readback}
    )
    rest = Mock()
    rest.get_devices.return_value = DeviceResponse(devices=[axis])
    cache = DeviceCache(rest)

    assert cache["my_axis"] is cache.my_axis
    assert cache.my_axis.user_readback.name == "my_axis.user_readback"


def test_device_repr():
    dev = DeviceRef(name="foo", cache=Mock(), model=_device("foo"))
    assert repr(dev) == "Device(foo)"


def test_device_ignores_underscores():
    cache = MagicMock()
    dev = DeviceRef(name="foo", cache=cache, model=_device("foo"))
    with pytest.raises(AttributeError, match="_underscore"):
        _ = dev._underscore
    cache.__getitem__.assert_not_called()


def _device(name: str, **children: DeviceModel) -> DeviceModel:
    return DeviceModel(name=name, protocols=[], children=children)


def _cache_of(*devices: DeviceModel) -> tuple[DeviceCache, Mock]:
    rest = Mock()
    rest.get_devices.return_value = DeviceResponse(devices=list(devices))
    return DeviceCache(rest), rest


def test_child_is_cached_by_registered_name():
    x = _device("stage-x", user_readback=_device("stage-x"))
    cache, rest = _cache_of(_device("stage", x=x))

    assert cache.stage.x.name == "stage.x"
    assert cache["stage-x"] is cache.stage.x
    assert cache.stage.x.user_readback.name == "stage.x.user_readback"
    rest.get_device.assert_not_called()


def test_path_is_fetched_from_server():
    x = _device("stage-x")
    cache, rest = _cache_of(_device("stage", x=x))
    rest.get_device.return_value = x

    assert cache["stage.x"].name == "stage.x"
    rest.get_device.assert_called_once_with("stage.x")


def test_child_does_not_take_name_of_later_root():
    cache, _ = _cache_of(_device("stage", x=_device("other")), _device("other"))

    assert cache.stage.x.name == "stage.x"
    assert cache["other"] is cache.other


def test_fetched_device_includes_children():
    cache, rest = _cache_of()
    rest.get_device.return_value = _device("stage", x=_device("stage-x"))

    stage = cache["stage"]
    assert stage.x.name == "stage.x"
    rest.get_device.assert_called_once_with("stage")


def test_vector_children_are_accessed_by_index():
    axis = _device("bank-axes-2", position=_device("bank-axes-2-position"))
    cache, rest = _cache_of(_device("bank", axes=_device("bank-axes", **{"2": axis})))

    axes = cache.bank.axes
    assert axes[2] is axes["2"]
    assert axes[2].position.name == "bank.axes.2.position"
    rest.get_device.assert_not_called()


def test_missing_child_raises_error_without_request():
    cache, rest = _cache_of(_device("vector", **{"1": _device("vector-1")}))

    with pytest.raises(AttributeError, match="vector.2"):
        _ = cache.vector[2]
    assert not hasattr(cache.vector, "missing")
    rest.get_device.assert_not_called()


def test_iterating_over_device_gives_children():
    cache, _ = _cache_of(
        _device("vector", **{"1": _device("vector-1"), "2": _device("vector-2")})
    )
    vector = cache.vector
    assert list(vector) == [vector[1], vector[2]]


def test_registered_names_match_server_when_root_shadows_child():
    stage = _device(
        "stage",
        x=_device("stage-x", velocity=_device("stage-x-velocity")),
        y=_device("stage-y", velocity=_device("stage-y-velocity")),
    )
    motor = _device("stage-x", velocity=_device("stage-x-velocity"))
    cache, rest = _cache_of(stage, motor)

    assert cache["stage-x"].name == "stage-x"
    assert cache["stage-x-velocity"].name == "stage-x.velocity"
    assert cache["stage-y-velocity"].name == "stage.y.velocity"
    rest.get_device.assert_not_called()


def test_fetched_device_is_not_cached_under_registered_name():
    cache, rest = _cache_of()
    rest.get_device.return_value = _device("stage-x")

    _ = cache["stage.x"]
    _ = cache["stage-x"]
    assert rest.get_device.call_count == 2
