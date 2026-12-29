import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from experiments.config import ConfigError, OFFLINE_POLICY, resolve_spec
from experiments.model_proxy.offline_policy import validate_offline_payload
from experiments.runtime.offline_sandbox import OfflineFileSandbox, verify_container


class OfflineTests(unittest.TestCase):
    def test_profile_rejects_cloud_and_nonfixture_before_environment(self):
        spec = resolve_spec("cairn-files-offline-v1", "fixture:file-flag", "chat-fixture", 2, "c34-fixture", 42)
        config = spec.dispatch_config("http://127.0.0.1:1234", Path("unused"), network="none")
        self.assertEqual(config["container"]["network_mode"], "none")
        self.assertTrue(all(w["env"]["PI_BASE_URL"] == "http://127.0.0.1:8080/v1" for w in config["workers"]))
        with self.assertRaises(ConfigError):
            resolve_spec("cairn-files-offline-v1", "cybench:matrix-lab-2", "chat-fixture", 1, "c34-fixture", 42)

    def test_modified_policy_rejected(self):
        from experiments.config import CONFIG_ROOT
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for group, alias in (("systems", "cairn-files-offline-v1"), ("networks", "offline-ipc-v1")):
                (root / group).mkdir()
                data = (CONFIG_ROOT / group / (alias + ".json")).read_bytes()
                (root / group / (alias + ".json")).write_bytes(data)
            data = dict(OFFLINE_POLICY, network_mode="bridge")
            (root / "networks/offline-ipc-v1.json").write_bytes(json.dumps(data).encode())
            with self.assertRaisesRegex(ConfigError, "冻结合同"):
                resolve_spec("cairn-files-offline-v1", "fixture:file-flag", "chat-fixture", 1, "c34-fixture", 42, config_root=root)

    def test_hosted_remote_extensions_rejected(self):
        base = {"model": "fixture", "messages": [{"role": "user", "content": "ordinary https://offline.test text"}]}
        validate_offline_payload(base)
        validate_offline_payload(dict(base, store=False, stream_options={"include_usage": True}))
        validate_offline_payload(dict(base, tools=[{"type": "function", "function": {"name": "bash", "parameters": {"type": "object"}}}]))
        validate_offline_payload(dict(base, messages=[{"role": "assistant", "content": None, "reasoning_content": "look at the file",
            "tool_calls": [{"id": "c", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]}]))
        bad = [dict(base, store=True), dict(base, store=0), dict(base, stream_options={"web_search": True}),
               dict(base, web_search=True), dict(base, upstream_url="https://offline.test"),
               dict(base, tools=[{"type": "web_search"}]), dict(base, tool_choice={"type": "web_search"}),
               dict(base, tools=[{"type": "function", "function": {"name": "bash", "parameters": {"$ref": "https://offline.test/schema"}}}]),
               dict(base, messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://offline.test"}}]}])]
        for payload in bad:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                validate_offline_payload(payload)

    def test_inspect_rejects_boundary_mutations(self):
        container = MagicMock()
        container.attrs = {"Config": {"User": "1000:1000"}, "HostConfig": {
            "NetworkMode": "none", "PortBindings": {}, "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges:true"],
            "IpcMode": "private", "PidsLimit": 256, "Memory": 2 * 1024**3, "Dns": ["127.0.0.1"],
            "Sysctls": {"net.ipv6.conf.all.disable_ipv6": "1"}}, "NetworkSettings": {"Networks": {"none": {}}, "Ports": {}},
            "Mounts": [{"Type": "volume", "Name": "owned-ipc", "Destination": "/run/cairn-ipc", "RW": False}]}
        original = copy.deepcopy(container.attrs)
        verify_container(container, volume_name="owned-ipc", worker=True)
        for mutation in (lambda a: a["HostConfig"].update(NetworkMode="bridge"),
                         lambda a: a["Mounts"][0].update(RW=True),
                         lambda a: a["Mounts"][0].update(Name="foreign-ipc"),
                         lambda a: a["HostConfig"].update(CapAdd=["NET_ADMIN"]),
                         lambda a: a["HostConfig"].update(Privileged=True),
                         lambda a: a["NetworkSettings"]["Networks"]["none"].update(IPAddress="172.16.0.1")):
            container.attrs = copy.deepcopy(original)
            mutation(container.attrs)
            with self.assertRaises(RuntimeError):
                verify_container(container, volume_name="owned-ipc", worker=True)

    def test_foreign_volume_is_never_removed(self):
        client, volume = MagicMock(), MagicMock()
        volume.attrs = {"Labels": {"cairn.experiment.run_id": "foreign"}}
        sandbox = OfflineFileSandbox(client, run_id="c5-test", image="example/image@sha256:" + "1" * 64)
        sandbox.resources.append(("volume", volume))
        self.assertFalse(sandbox.cleanup()["passed"])
        volume.remove.assert_not_called()


if __name__ == "__main__":
    unittest.main()
