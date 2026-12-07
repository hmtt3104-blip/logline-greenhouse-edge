
from greenhouse_bridge.tuya_devices import Device, TuyaDevices
from greenhouse_bridge.tuya_discovery import AddressDiscovery


def test_last_tuya_address_stays_bound_to_enrolled_mac(tmp_path):
    file = tmp_path / "addresses.json"
    address_book = AddressDiscovery(file)
    default = "192.168.1.15"
    expected = "192.168.1.45"
    mac = "00:11:22:33:44:55"
    address_book.remember("device-1", mac, expected)
    reloaded = AddressDiscovery(file)
    assert reloaded.last_address("device-1", mac, default) == expected
    assert reloaded.last_address("device-1", "00:11:22:33:44:66", default) == default


def test_recovery_cache_requires_verified_status(tmp_path):
    device = Device("plug", "Plug", "192.168.1.15", "id", "0123456789ABCDEF", 3.5, "outlet",
                    "00:11:22:33:44:55")
    adapter = TuyaDevices.__new__(TuyaDevices)
    adapter.discovery = AddressDiscovery(tmp_path / "address-cache.json")
    adapter.addresses = {"plug": device.address}
    adapter.discovery.candidates = lambda seed, mac: ["192.168.1.22", "192.168.1.23"]
    class Plug:
        def __init__(self, address):
            self.address = address

        def status(self):
            return {"dps": {"1": False}} if self.address == "192.168.1.23" else {}

        def close(self):
            pass

    adapter._open = lambda device, address=None: Plug(address)
    assert adapter._rediscover(device) == {"1": False}
    assert adapter.addresses["plug"] == "192.168.1.23"
    assert adapter.discovery.last_address("id", device.mac, device.address) == "192.168.1.23"

