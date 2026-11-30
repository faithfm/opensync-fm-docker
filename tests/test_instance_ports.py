import unittest
from pathlib import Path
from unittest.mock import patch

from install import choose_port, managed_port, published_ports


class InstancePorts(unittest.TestCase):
    def setUp(self):
        self.container = {
            "Config": {"Image": "faithfm/opensyncfm:latest"},
            "HostConfig": {"PortBindings": {"4000/tcp": [{"HostIp": "", "HostPort": "4010"}]}},
            "Mounts": [{"Type": "bind", "Source": "/opensyncfm-one", "Destination": "/app/storage"}],
            "State": {"Running": False},
        }

    def test_stopped_container_still_reserves_port(self):
        fleet = {"opensyncfm-one": self.container}
        with patch("install.port_available", return_value=True), self.assertRaises(ValueError):
            choose_port("two", "opensyncfm-two", None, 4010, {}, fleet, published_ports(fleet), False)

    def test_can_select_existing_instance_or_use_another_port(self):
        fleet = {"opensyncfm-one": self.container}
        args = ("two", "opensyncfm-two", None, 4010, {}, fleet, published_ports(fleet), True)
        with patch("builtins.input", return_value="yes"):
            self.assertEqual(choose_port(*args), ("one", None))
        with patch("builtins.input", side_effect=["no", "4011"]), patch("install.port_available", return_value=True):
            self.assertEqual(choose_port(*args), (None, 4011))

    def test_unrelated_storage_and_private_bindings_are_not_adopted(self):
        self.assertIsNone(managed_port(self.container, Path("/opensyncfm-two")))
        self.container["HostConfig"]["PortBindings"]["4000/tcp"][0]["HostIp"] = "127.0.0.1"
        self.assertIsNone(managed_port(self.container, Path("/opensyncfm-one")))


if __name__ == "__main__":
    unittest.main()
