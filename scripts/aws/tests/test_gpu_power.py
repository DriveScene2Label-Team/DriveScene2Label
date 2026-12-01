import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from environment import Environment
from templates import BUILDERS


class GpuPowerTests(unittest.TestCase):
    def setUp(self):
        self.env = Environment.__new__(Environment)
        self.env.foundation = {"Cluster": "cluster"}
        self.ec2, self.ecs = Mock(), Mock()
        self.env.clients = {"ecs": self.ecs, "ec2": self.ec2}
        self.stack = {"StackStatus": "CREATE_COMPLETE", "StackId": "stack/gpu/original",
                      "Parameters": [{"ParameterKey": "CameraVolumeId", "ParameterValue": "data"},
                                     {"ParameterKey": "AiImage", "ParameterValue": "image"}],
                      "Outputs": [{"OutputKey": "GpuInstance", "OutputValue": "i-original"},
                                  {"OutputKey": "AiService", "OutputValue": "ai"}]}
        self.env.stack = Mock(return_value=self.stack)
        self.env.delete_stack, self.env.deploy_stack = Mock(), Mock()
        self.env.drain, self.env.set_workers, self.env.resume = Mock(), Mock(), Mock()
        self.env.verify_gpu_model = Mock()
        self.state = {"keep": "existing"}
        self.env.read_control = Mock(side_effect=lambda key: (copy.deepcopy(self.state), "etag"))
        self.env.write_control = Mock(side_effect=self.save)
        self.host = {"InstanceId": "i-original", "State": {"Name": "running"}, "RootDeviceType": "ebs", "RootDeviceName": "/root",
                     "BlockDeviceMappings": [{"DeviceName": device, "Ebs": {"VolumeId": disk, "Status": "attached", "DeleteOnTermination": root}}
                                             for device, disk, root in [("/root", "cache", True), ("/data", "data", False)]]}
        self.ec2.describe_instances.return_value = {"Reservations": [{"Instances": [self.host]}]}
        self.ec2.stop_instances.side_effect = lambda InstanceIds: self.set_state("stopped")
        self.ec2.start_instances.side_effect = lambda InstanceIds: self.set_state("running")
        self.service = {"status": "ACTIVE", "runningCount": 1, "desiredCount": 1, "pendingCount": 0,
                        "deployments": [{"rolloutState": "COMPLETED"}]}
        self.ecs.describe_services.return_value = {"services": [self.service]}
        self.ecs.update_service.side_effect = self.scale
        self.ecs.list_container_instances.return_value = {"containerInstanceArns": ["original-agent"]}
        self.ecs.list_tasks.return_value = {"taskArns": ["task"]}
        self.ecs.get_paginator.return_value.paginate.return_value = [{"taskArns": []}]
        self.task = {"containerInstanceArn": "original-agent", "lastStatus": "RUNNING", "healthStatus": "HEALTHY"}
        self.ecs.describe_tasks.return_value = {"tasks": [self.task]}
        def check(label, predicate, **kwargs):
            result = predicate()
            if not result:
                raise RuntimeError("not ready: " + label)
            return result
        wait = patch("environment.wait_until", side_effect=check)
        wait.start()
        self.addCleanup(wait.stop)

    def set_state(self, state):
        self.host["State"]["Name"] = state

    def save(self, key, state, IfMatch):
        self.assertEqual((key, IfMatch), ("state", "etag"))
        self.state = copy.deepcopy(state)

    def scale(self, *, cluster, service, desiredCount):
        self.service.update(desiredCount=desiredCount, runningCount=desiredCount)

    def test_roundtrip_and_repeated_actions_keep_ec2_both_disks_and_service(self):
        self.env.pause_gpu()
        self.env.pause_gpu()
        self.ec2.stop_instances.assert_called_once_with(InstanceIds=["i-original"])
        self.assertTrue(self.state["gpu_power"]["paused"])
        self.assertEqual(self.state["gpu_power"]["disks"], {"/root": "cache", "/data": "data"})
        self.env.gpu_start("image")  # normal start after park, before the app is recreated
        self.env.verify_gpu_model.assert_called_once()
        self.env.resume_gpu()
        self.ec2.start_instances.assert_called_once_with(InstanceIds=["i-original"])
        self.assertEqual([args.kwargs["desiredCount"] for args in self.ecs.update_service.call_args_list], [0, 1])
        self.assertFalse(self.state["gpu_power"]["paused"])
        self.assertEqual(self.state["keep"], "existing")
        self.env.delete_stack.assert_not_called()
        self.env.deploy_stack.assert_not_called()

    def test_waits_for_stopping_task_even_with_zero_service_counts(self):
        self.ecs.get_paginator.return_value.paginate.return_value = [{"taskArns": ["task"]}]
        self.task["lastStatus"] = "STOPPING"
        with self.assertRaisesRegex(RuntimeError, "all GPU tasks"):
            self.env.pause_gpu()
        self.ec2.stop_instances.assert_not_called()
        self.task["lastStatus"] = "STOPPED"
        self.env.pause_gpu()
        self.ec2.stop_instances.assert_called_once()

    def test_camera_disk_retention_and_swap_are_checked_before_power_changes(self):
        self.host["BlockDeviceMappings"][1]["Ebs"]["DeleteOnTermination"] = True
        with self.assertRaisesRegex(RuntimeError, "retention"):
            self.env.pause_gpu()
        self.ecs.update_service.assert_not_called()
        self.host["BlockDeviceMappings"][1]["Ebs"]["DeleteOnTermination"] = False
        self.env.pause_gpu()
        self.host["BlockDeviceMappings"][0]["Ebs"]["VolumeId"] = "different"
        with self.assertRaisesRegex(RuntimeError, "EBS volumes changed"):
            self.env.resume_gpu()
        self.ec2.start_instances.assert_not_called()

    def test_only_healthy_task_on_original_registered_host_can_enable_workers(self):
        self.env.switch_gpu(False)
        self.task["containerInstanceArn"] = "another-host"
        with self.assertRaisesRegex(RuntimeError, "healthy AI service"):
            self.env.switch_gpu(True)
        self.assertTrue(self.state["gpu_power"]["paused"])
        self.assertEqual(self.env.set_workers.call_args_list, [call(False), call(False)])
        self.task["containerInstanceArn"] = "original-agent"
        self.task["healthStatus"] = "UNHEALTHY"
        with self.assertRaisesRegex(RuntimeError, "healthy AI service"):
            self.env.switch_gpu(True)
        self.task["healthStatus"] = "HEALTHY"
        self.env.switch_gpu(True)
        self.env.set_workers.assert_called_with(True)
        self.ec2.start_instances.assert_called_once()

    def test_paused_image_publish_rejected_before_control_or_compute_mutation(self):
        self.env.foundation["AiRepository"] = "example/ai"
        self.env.pause_gpu()
        self.env.write_control.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "Resume the retained GPU"):
            self.env.publish("ai", "example/ai@sha256:" + "a" * 64)
        self.env.write_control.assert_not_called()
        self.ec2.start_instances.assert_not_called()

    def test_iam_power_targets_only_stack_host_and_database(self):
        policies = BUILDERS["foundation"]()["Resources"]["GithubRole"]["Properties"]["Policies"]
        statements = policies[0]["PolicyDocument"]["Statement"]
        power = next(s for s in statements if "ec2:StartInstances" in s.get("Action", []))
        conditions = power["Condition"]["StringEquals"]
        self.assertEqual(conditions["ec2:ResourceTag/Project"], {"Ref": "Project"})
        self.assertIn("gpu", str(conditions["ec2:ResourceTag/aws:cloudformation:stack-name"]))
        self.assertEqual(conditions["ec2:ResourceTag/aws:cloudformation:logical-id"], "Host")
        rds = next(s for s in statements if "rds:StopDBInstance" in s.get("Action", []))
        self.assertIn("rds:StartDBInstance", rds["Action"])
        self.assertIn("database", str(rds["Resource"]))
        self.assertNotIn("*", str(rds["Resource"]))
