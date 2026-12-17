from blueapi.service.model import DeviceModel

from .protocols import ClientObjectRef, RestClientProtocol
from .rest import NotFoundError


class DeviceCache:
    """Cache and lazily resolve devices from a Blueapi server."""

    def __init__(self, rest: RestClientProtocol):
        self._rest = rest
        self._cache = {}
        self._roots = [
            DeviceRef(name=model.name, cache=self, model=model)
            for model in rest.get_devices().devices
        ]
        for root in self._roots:
            self._cache[root.name] = root
            if root.name.startswith("_"):
                continue
            setattr(self, root.name, root)

    def __getitem__(self, name: str) -> "DeviceRef":
        """Get a device by name, fetching it from the server if necessary.

        Any name other than a root device, such as a registered child name or a
        dotted path, is resolved by the server once and then cached under that name.

        Args:
            name: The fully-qualified name of the device.

        Returns:
            A reference to the requested device.

        Raises:
            AttributeError: If no device with the given name exists.
        """
        if dev := self._cache.get(name):
            return dev
        try:
            model = self._rest.get_device(name)
        except NotFoundError as e:
            raise AttributeError(f"No device named '{name}' available") from e
        # Cached under the name looked up, not model.name, as only the server knows
        # which device a registered name belongs to
        device = self._cache[name] = DeviceRef(name=name, cache=self, model=model)
        return device

    def __getattr__(self, name: str) -> "DeviceRef":
        if name.startswith("_"):
            return super().__getattribute__(name)
        return self[name]

    def __iter__(self):
        return iter(self._roots)

    def __repr__(self) -> str:
        return f"DeviceCache({len(self._roots)} devices)"


class DeviceRef(ClientObjectRef):
    """Reference to a device exposed by Blueapi.

    Child devices can be accessed using attribute-style access, for example
    ``devices.my_device.child``. Children of a ``DeviceVector`` can be accessed by
    index, for example ``devices.my_vector[1]``.
    """

    name: str
    model: DeviceModel
    children: dict[str, "DeviceRef"]
    _cache: DeviceCache

    def __init__(
        self,
        name: str,
        cache: DeviceCache,
        model: DeviceModel,
    ):
        self.name = name
        self.model = model
        self._cache = cache
        self.children = {
            attr: DeviceRef(name=f"{name}.{attr}", cache=cache, model=child)
            for attr, child in model.children.items()
        }

    def __getattr__(self, name: str) -> "DeviceRef":
        if name.startswith("_"):
            raise AttributeError(f"No child device named {name}")
        return self[name]

    def __getitem__(self, key: str | int) -> "DeviceRef":
        # Keys are always strings in the JSON from the server, even for a DeviceVector
        name = str(key)
        if name not in self.children:
            raise AttributeError(f"No device named '{self.name}.{name}' available")
        return self.children[name]

    def __iter__(self):
        return iter(self.children.values())

    def __dir__(self):
        return [*super().__dir__(), *self.children]

    def __repr__(self):
        return f"Device({self.name})"
