from unittest.mock import MagicMock, Mock

import pytest

from blueapi.client.device_cache import DeviceCache, DeviceRef
from blueapi.client.rest import NotFoundError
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


def test_bracket_access_with_same_named_child():
    readback = DeviceModel(name="my_axis", protocols=[])
    axis = DeviceModel(
        name="my_axis", protocols=[], children={"user_readback": readback}
    )
    rest = Mock()
    rest.get_devices.return_value = DeviceResponse(devices=[axis])
    cache = DeviceCache(rest)

    assert cache["my_axis"] is cache.my_axis
    assert cache["my_axis.user_readback"] is cache.my_axis.user_readback


def test_child_devices_has_parent():
    cache = MagicMock()
    model = Mock()
    model.name = "stage"
    parent = DeviceRef(name="stage", cache=cache, model=Mock())
    child = DeviceRef(name="stage-x", cache=cache, model=Mock(), parent=parent)
    assert child.parent is parent


def test_parent_devices_has_no_parent():
    cache = MagicMock()
    model = Mock()
    model.name = "stage"
    parent = DeviceRef(name="stage", cache=cache, model=Mock(), parent=None)
    assert parent.parent is None


def test_device_repr():
    cache = Mock()
    model = Mock()
    model.name = "foo"
    dev = DeviceRef(name="foo", cache=cache, model=model)
    assert repr(dev) == "Device(foo)"


def test_device_ignores_underscores():
    cache = MagicMock()
    model = Mock()
    model.name = "foo"
    dev = DeviceRef(name="foo", cache=cache, model=model)
    with pytest.raises(AttributeError, match="_underscore"):
        _ = dev._underscore
    cache.__getitem__.assert_not_called()


def _device(name: str, **children: DeviceModel) -> DeviceModel:
    return DeviceModel(name=name, protocols=[], children=children)


def _cache_of(*devices: DeviceModel) -> tuple[DeviceCache, Mock]:
    rest = Mock()
    rest.get_devices.return_value = DeviceResponse(devices=list(devices))
    return DeviceCache(rest), rest


def test_child_is_cached_by_registered_name_and_path():
    x = _device("stage-x", user_readback=_device("stage-x"))
    cache, rest = _cache_of(_device("stage", x=x))

    assert cache.stage.x.name == "stage.x"
    assert cache["stage-x"] is cache.stage.x
    assert cache["stage.x"] is cache.stage.x
    assert cache["stage.x.user_readback"] is cache.stage.x.user_readback
    rest.get_device.assert_not_called()


def test_child_does_not_take_name_of_later_root():
    cache, _ = _cache_of(_device("stage", x=_device("other")), _device("other"))

    assert cache.stage.x.name == "stage.x"
    assert cache["other"] is cache.other
    assert cache.other.parent is None


def test_fetched_device_includes_children():
    cache, rest = _cache_of()
    rest.get_device.return_value = _device("stage", x=_device("stage-x"))

    stage = cache["stage"]
    assert stage.x.name == "stage.x"
    assert stage.x.parent is stage
    rest.get_device.assert_called_once_with("stage")


def test_vector_children_are_accessed_by_index():
    axis = _device("bank-axes-2", position=_device("bank-axes-2-position"))
    cache, rest = _cache_of(_device("bank", axes=_device("bank-axes", **{"2": axis})))

    axes = cache.bank.axes
    assert axes[2] is axes["2"]
    assert axes[2].position.name == "bank.axes.2.position"
    rest.get_device.assert_not_called()


def test_missing_index_raises_error():
    cache, rest = _cache_of(_device("vector", **{"1": _device("vector-1")}))
    rest.get_device.side_effect = NotFoundError()

    with pytest.raises(AttributeError, match="vector.2"):
        _ = cache.vector[2]


def test_iterating_over_device_gives_children():
    cache, _ = _cache_of(
        _device("vector", **{"1": _device("vector-1"), "2": _device("vector-2")})
    )
    vector = cache.vector
    assert list(vector) == [vector[1], vector[2]]
