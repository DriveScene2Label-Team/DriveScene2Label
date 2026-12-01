import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from environment import Environment
from templates import BUILDERS


def resolve_camera(value, enabled):
    """Evaluate camera conditionals while leaving other CloudFormation intrinsics intact."""
    if isinstance(value, list):
        return [item for entry in value if (item := resolve_camera(entry, enabled)) is not None]
    if not isinstance(value, dict):
        return value
    if "Fn::If" in value and value["Fn::If"][0] == "CameraEnabled":
        return resolve_camera(value["Fn::If"][1 if enabled else 2], enabled)
    if value == {"Ref": "AWS::NoValue"}:
        return None
    return {key: item for key, entry in value.items() if (item := resolve_camera(entry, enabled)) is not None}


class CameraTaskTest(unittest.TestCase):
    def test_ordinary_gpu_keeps_single_full_ai(self):
        gpu = BUILDERS["gpu"]()
        self.assertTrue(all(gpu["Parameters"][key]["Default"] == "" for key in ["CameraSecret", "CameraVolumeId", "CameraBrokerImage"]))
        resources = resolve_camera(gpu["Resources"], False)
        task = resources["Task"]["Properties"]
        self.assertEqual([v["Name"] for v in task["Volumes"]], ["models", "uploads", "results"])
        self.assertEqual([v["Name"] for v in task["ContainerDefinitions"]], ["ai"])
        ai = task["ContainerDefinitions"][0]
        self.assertEqual(ai["PortMappings"], [{"ContainerPort": 8000, "HostPort": 8000}])
        self.assertNotIn("Secrets", ai)
        self.assertNotIn("Volumes", resources["Host"]["Properties"])

    def test_camera_task_uses_one_gpu_and_distinct_durable_mounts(self):
        resources = resolve_camera(BUILDERS["gpu"]()["Resources"], True)
        task = resources["Task"]["Properties"]
        ai, broker = task["ContainerDefinitions"]
        self.assertEqual(ai["ResourceRequirements"], [{"Type": "GPU", "Value": "1"}])
        self.assertNotIn("ResourceRequirements", broker)
        self.assertNotIn("PortMappings", broker)
        self.assertEqual(ai["DependsOn"], [{"ContainerName": "camera-broker", "Condition": "HEALTHY"}])
        self.assertEqual({e["Name"] for e in ai["Secrets"]}, {"CAMERA_QUEUE_PASSWORD", "CAMERA_INGEST_TOKEN"})
        self.assertEqual([e["Name"] for e in broker["Secrets"]], ["RABBITMQ_DEFAULT_PASS"])
        self.assertEqual({e["Name"]: e["Value"] for e in broker["Environment"]}["RABBITMQ_NODE_IP_ADDRESS"], "127.0.0.1")
        mounts = {v["Name"]: v["Host"]["SourcePath"] for v in task["Volumes"]}
        self.assertEqual(mounts["camera-broker"], "/var/lib/drivescene-camera/rabbitmq")
        self.assertEqual(mounts["camera-jobs"], "/var/lib/drivescene-camera/jobs-data")
        self.assertEqual(ai["MountPoints"][-1]["ContainerPath"], "/camera/jobs-data")
        self.assertEqual(resources["Host"]["Properties"]["Volumes"][0]["VolumeId"], {"Ref": "CameraVolumeId"})
        env = {e["Name"]: e["Value"] for e in ai["Environment"]}
        self.assertEqual(env["GPU_DEVICE_LOCK"], env["CAMERA_INGEST_ROOT"] + "/locks/gpu.lock")
        self.assertEqual(env["CAMERA_AMQP_PORT"], "5673")
        foundation = BUILDERS["foundation"]()["Resources"]
        for key in ["App", "Node"]:
            rule = foundation["CameraFrom" + key]
            self.assertEqual(rule["Condition"], "CameraEnabled")
            self.assertEqual(rule["Properties"]["SourceSecurityGroupId"], {"Ref": key + "SecurityGroup"})
            self.assertEqual(rule["Properties"]["FromPort"], 8791)


class CameraShutdownTest(unittest.TestCase):
    def setUp(self):
        self.env = Environment.__new__(Environment)
        self.env.project = "ds2l"
        self.env.foundation = {"Cluster": "cluster"}
        self.ec2, self.ecs = Mock(), Mock()
        self.env.clients = {"ec2": self.ec2, "ecs": self.ecs}
        self.env.stack = Mock(return_value={"Outputs": [{"OutputKey": "GpuInstance", "OutputValue": "host"},
            {"OutputKey": "AiService", "OutputValue": "service"}], "Parameters": [{"ParameterKey": "CameraVolumeId", "ParameterValue": "volume"}]})
        self.env.delete_stack = Mock()
        self.volume = {"Encrypted": True, "AvailabilityZone": "zone", "Tags": [{"Key": "Project", "Value": "ds2l"},
            {"Key": "Purpose", "Value": "camera-ingest"}], "State": "available", "Attachments": []}
        self.ec2.describe_volumes.return_value = {"Volumes": [self.volume]}
        self.mapping = {"VolumeId": "volume", "DeleteOnTermination": False}
        self.ec2.describe_instances.return_value = {"Reservations": [{"Instances": [{"BlockDeviceMappings": [{"Ebs": self.mapping}]}]}]}

    def test_rejects_demo_unencrypted_wrong_zone_and_busy_disks(self):
        self.env.verify_camera_volume("volume", "zone")
        for override in [{"Tags": []}, {"Encrypted": False}, {"AvailabilityZone": "different"}, {"MultiAttachEnabled": True},
                         {"State": "in-use", "Attachments": [{"InstanceId": "other", "State": "attached"}]}]:
            self.ec2.describe_volumes.return_value = {"Volumes": [{**self.volume, **override}]}
            with self.subTest(override=override), self.assertRaises(RuntimeError):
                self.env.verify_camera_volume("volume", "zone")

    def test_refuses_unknown_disk_retention_before_service_changes(self):
        self.mapping["DeleteOnTermination"] = True
        with self.assertRaisesRegex(RuntimeError, "disk retention"):
            self.env.stop_gpu()
        self.ecs.update_service.assert_not_called()
        self.ec2.stop_instances.assert_not_called()
        self.env.delete_stack.assert_not_called()

    @patch("environment.wait_until")
    def test_shutdown_waits_for_work_and_clean_os_stop_before_stack_delete(self, wait):
        def check_once(label, predicate, timeout):
            if not predicate():
                raise RuntimeError("busy")
        wait.side_effect = check_once
        self.ecs.describe_services.return_value = {"services": [{"desiredCount": 0, "runningCount": 1, "pendingCount": 0}]}
        with self.assertRaisesRegex(RuntimeError, "busy"):
            self.env.stop_gpu()
        self.ec2.stop_instances.assert_not_called()
        self.ecs.describe_services.return_value["services"][0]["runningCount"] = 0
        waiter = self.ec2.get_waiter.return_value
        waiter.wait.side_effect = RuntimeError("stop failed")
        with self.assertRaisesRegex(RuntimeError, "stop failed"):
            self.env.stop_gpu()
        self.env.delete_stack.assert_not_called()
        waiter.wait.side_effect = None
        self.env.stop_gpu()
        self.env.delete_stack.assert_called_once_with("gpu")

    def test_legacy_stop_uses_original_stack_path(self):
        self.env.stack.return_value = {"Parameters": []}
        self.env.stop_gpu()
        self.ecs.update_service.assert_not_called()
        self.env.delete_stack.assert_called_once_with("gpu")
