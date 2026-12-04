import copy
import json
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
        self.env.project, self.env.region = "ds2l", "ap-northeast-2"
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
        self.images = {"ai": "image"}
        self.env.read_control = Mock(side_effect=lambda key: (copy.deepcopy(self.images if key == "images" else self.state), "etag"))
        self.env.write_control = Mock(side_effect=self.save)
        self.host = {"InstanceId": "i-original", "ImageId": "ami-0123456789abcdef0", "State": {"Name": "running"}, "RootDeviceType": "ebs", "RootDeviceName": "/root",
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

    def save(self, key, state, IfMatch=None):
        self.assertIn(IfMatch, (None, "etag"))
        if key == "images":
            self.images = copy.deepcopy(state)
        else:
            self.assertEqual(key, "state")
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

    def test_parked_image_publish_records_latest_without_touching_compute_or_apps(self):
        self.env.foundation["AiRepository"] = "example/ai"
        self.env.pause_gpu()
        self.env.stack.side_effect = lambda component: self.stack if component == "gpu" else None
        self.env.write_control.reset_mock()
        self.ecs.update_service.reset_mock()
        original_state = copy.deepcopy(self.state)
        for digest in ("a", "b"):
            self.env.publish("ai", "example/ai@sha256:" + digest * 64)
        self.assertEqual(self.images["ai"], "example/ai@sha256:" + "b" * 64)
        self.assertEqual(self.state, original_state)
        self.assertTrue(all(c.args[0] == "images" for c in self.env.write_control.call_args_list))
        self.ec2.start_instances.assert_not_called()
        self.ecs.update_service.assert_not_called()
        self.env.deploy_stack.assert_not_called()
        self.env.drain.assert_not_called()
        self.env.resume.assert_not_called()

    def test_start_after_park_applies_pending_image_on_original_host_and_disks(self):
        self.env.pause_gpu()
        self.state.update(phase="starting", retained={"gpu_instance": "i-original"})
        original_disks = copy.deepcopy(self.host["BlockDeviceMappings"])
        self.env.gpu_start("new-image")
        self.ec2.start_instances.assert_called_once_with(InstanceIds=["i-original"])
        self.env.deploy_stack.assert_called_once_with("gpu", {**self.env.foundation, "AiImage": "new-image"})
        self.assertEqual(self.host["BlockDeviceMappings"], original_disks)
        self.env.verify_gpu_model.assert_called_once()

    def test_rolled_back_gpu_creation_records_image_without_recreating_compute(self):
        self.env.foundation["AiRepository"] = "example/ai"
        self.stack["StackStatus"] = "ROLLBACK_COMPLETE"
        self.env.gpu_start = Mock()
        image = "example/ai@sha256:" + "a" * 64
        self.env.publish("ai", image)
        self.assertEqual(self.images["ai"], image)
        self.env.gpu_start.assert_not_called()
        self.env.deploy_stack.assert_not_called()
        self.env.delete_stack.assert_not_called()
        self.env.drain.assert_not_called()
        self.env.resume.assert_not_called()
        self.ec2.start_instances.assert_not_called()

    def test_rolled_back_app_stacks_stay_off_and_partial_runtime_stays_an_error(self):
        self.env.foundation["AppRepository"] = "example/app"
        image = "example/app@sha256:" + "a" * 64
        for app, eks in [(None, "ROLLBACK_COMPLETE"), ("ROLLBACK_COMPLETE", None),
                         ("ROLLBACK_COMPLETE", "ROLLBACK_COMPLETE"),
                         ("ROLLBACK_COMPLETE", "CREATE_COMPLETE"), ("CREATE_COMPLETE", "ROLLBACK_COMPLETE")]:
            with self.subTest(app=app, eks=eks):
                stacks = {name: {"StackStatus": status} if status else None for name, status in [("app", app), ("eks", eks)]}
                self.env.stack.side_effect = lambda name: stacks.get(name)
                if "CREATE_COMPLETE" in (app, eks):
                    with self.assertRaisesRegex(RuntimeError, "partially running"):
                        self.env.publish("app", image)
                else:
                    self.env.publish("app", image)
                self.assertEqual(self.images["app"], image)
                self.env.deploy_stack.assert_not_called()
                self.env.delete_stack.assert_not_called()
                self.env.drain.assert_not_called()
                self.env.resume.assert_not_called()

    def test_gpu_resume_applies_desired_image_before_enabling_workers(self):
        self.env.pause_gpu()
        self.images["ai"] = "new-image"
        events = []
        self.env.deploy_stack.side_effect = lambda *args: events.append("deploy")
        self.env.verify_gpu_model.side_effect = lambda: events.append("healthy")
        self.env.set_workers.side_effect = lambda enabled: events.append(("workers", enabled))
        self.env.switch_gpu(True)
        self.assertEqual(events, ["deploy", "healthy", ("workers", True)])
        self.assertEqual(self.images["ai"], "new-image")
        self.assertEqual(self.state["ai_image"], "new-image")

    def test_pending_image_failure_keeps_workers_disabled_and_desired_digest(self):
        self.env.pause_gpu()
        self.images["ai"] = "new-image"
        self.state["ai_image"] = "previous-image"
        self.env.deploy_stack.side_effect = RuntimeError("image update rolled back")
        with self.assertRaisesRegex(RuntimeError, "rolled back"):
            self.env.switch_gpu(True)
        self.env.set_workers.assert_called_once_with(False)
        self.assertEqual(self.images["ai"], "new-image")
        self.assertEqual(self.state["ai_image"], "previous-image")
        self.env.verify_gpu_model.assert_not_called()

    def test_existing_gpu_update_pins_actual_ami_and_blocks_host_mutation(self):
        formation = self.env.clients["cloudformation"] = Mock()
        self.env.foundation["FormationRole"] = "formation-role"
        supplied = {key: "value" for key, spec in BUILDERS["gpu"]()["Parameters"].items() if "Default" not in spec}
        supplied["GpuAmi"] = "ami-untrusted-request"
        Environment.deploy_stack(self.env, "gpu", supplied)
        request = formation.update_stack.call_args.kwargs
        template = json.loads(request["TemplateBody"])
        parameters = {p["ParameterKey"]: p["ParameterValue"] for p in request["Parameters"]}
        self.assertEqual(template["Parameters"]["GpuAmi"], {"Type": "AWS::EC2::Image::Id"})
        self.assertEqual(parameters["GpuAmi"], self.host["ImageId"])
        policy = json.loads(request["StackPolicyDuringUpdateBody"])["Statement"]
        self.assertIn({"Effect": "Deny", "Principal": "*", "Action": "Update:*", "Resource": "LogicalResourceId/Host"}, policy)
        self.assertIn({"Effect": "Allow", "Principal": "*", "Action": "Update:*", "Resource": "*"}, policy)
        formation.create_stack.assert_not_called()

    def test_existing_gpu_update_rejects_changed_disk_identity(self):
        formation = self.env.clients["cloudformation"] = Mock()
        self.env.foundation["FormationRole"] = "formation-role"
        supplied = {key: "value" for key, spec in BUILDERS["gpu"]()["Parameters"].items() if "Default" not in spec}
        formation.update_stack.side_effect = lambda **kwargs: self.host["BlockDeviceMappings"][0]["Ebs"].update(VolumeId="replacement")
        with self.assertRaisesRegex(RuntimeError, "EBS volumes changed"):
            Environment.deploy_stack(self.env, "gpu", supplied)

    def test_new_gpu_creation_keeps_ssm_ami_selection_without_update_policy(self):
        formation = self.env.clients["cloudformation"] = Mock()
        self.env.foundation["FormationRole"] = "formation-role"
        self.env.stack.side_effect = [None, self.stack, self.stack]
        supplied = {key: "value" for key, spec in BUILDERS["gpu"]()["Parameters"].items() if "Default" not in spec}
        Environment.deploy_stack(self.env, "gpu", supplied)
        request = formation.create_stack.call_args.kwargs
        self.assertEqual(json.loads(request["TemplateBody"])["Parameters"]["GpuAmi"]["Type"],
                         "AWS::SSM::Parameter::Value<AWS::EC2::Image::Id>")
        self.assertNotIn("StackPolicyDuringUpdateBody", request)
        formation.update_stack.assert_not_called()

    def test_live_publish_rolls_back_image_pointer_and_runtime_on_failed_update(self):
        self.env.foundation["AiRepository"] = "example/ai"
        self.env.gpu_start = Mock(side_effect=[RuntimeError("new image unhealthy"), None])
        with self.assertRaisesRegex(RuntimeError, "unhealthy"):
            self.env.publish("ai", "example/ai@sha256:" + "a" * 64)
        self.assertEqual(self.env.gpu_start.call_args_list, [call("example/ai@sha256:" + "a" * 64), call("image")])
        self.assertEqual(self.images["ai"], "image")
        self.env.resume.assert_called_once()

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

    def test_stack_policy_permission_is_limited_to_the_gpu_stack(self):
        statements = BUILDERS["foundation"]()["Resources"]["GithubRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        permissions = [s for s in statements if "cloudformation:SetStackPolicy" in s.get("Action", [])]
        self.assertEqual(len(permissions), 1)
        context = {"Project": "ds2l", "AWS::Partition": "aws", "AWS::Region": "ap-northeast-2", "AWS::AccountId": "189750306426"}
        def resolve(value):
            if isinstance(value, str):
                return value
            if "Ref" in value:
                return context[value["Ref"]]
            separator, parts = value["Fn::Join"]
            return separator.join(resolve(part) for part in parts)
        self.assertEqual(resolve(permissions[0]["Resource"]), "arn:aws:cloudformation:ap-northeast-2:189750306426:stack/ds2l-gpu/*")
