import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from environment import Environment
from templates import BUILDERS
from kubernetes import resources


class LifecycleSafetyTests(unittest.TestCase):
    def setUp(self):
        self.environment = Environment.__new__(Environment)
        self.environment.project = "ds2l"
        self.environment.region = "ap-northeast-2"
        self.environment.foundation = {"AppRepository": "example/ds2l-app", "AiRepository": "example/ds2l-ai"}
        self.rds = Mock()
        self.environment.clients = {"rds": self.rds}
        self.environment.database = Mock(return_value={"DBInstanceIdentifier": "ds2l-database", "EngineVersion": "16.11"})
        self.environment.read_control = Mock(return_value=({"ever_started": True}, '"etag"'))
        self.environment.write_control = Mock()
        self.environment.verify_snapshot = Mock()

    def test_snapshot_failure_never_deletes_database(self):
        self.rds.create_db_snapshot.side_effect = RuntimeError("snapshot failed")
        with self.assertRaisesRegex(RuntimeError, "snapshot failed"):
            self.environment.snapshot_and_delete_database()
        self.rds.delete_db_instance.assert_not_called()

    @patch("environment.wait_until")
    def test_snapshot_verification_failure_never_deletes_database(self, wait):
        self.environment.verify_snapshot.side_effect = RuntimeError("not encrypted")
        with self.assertRaisesRegex(RuntimeError, "not encrypted"):
            self.environment.snapshot_and_delete_database()
        self.rds.delete_db_instance.assert_not_called()

    @patch("environment.wait_until")
    def test_recovery_record_failure_never_deletes_database(self, wait):
        self.environment.write_control.side_effect = RuntimeError("S3 unavailable")
        with self.assertRaisesRegex(RuntimeError, "S3 unavailable"):
            self.environment.snapshot_and_delete_database()
        self.rds.delete_db_instance.assert_not_called()

    @patch("environment.wait_until")
    def test_readback_mismatch_never_deletes_database(self, wait):
        self.environment.read_control.side_effect = [({"ever_started": True}, '"etag"'), ({"snapshot": "old-snapshot"}, '"etag2"')]
        with self.assertRaisesRegex(RuntimeError, "not persisted"):
            self.environment.snapshot_and_delete_database()
        self.rds.delete_db_instance.assert_not_called()

    @patch("environment.wait_until")
    def test_success_deletes_only_after_verified_durable_recovery(self, wait):
        events, durable = [], {}
        self.environment.verify_snapshot.side_effect = lambda snapshot: events.append("verified")
        def save(key, state, **kwargs):
            durable.update(copy.deepcopy(state))
            events.append("saved")
        self.environment.write_control.side_effect = save
        self.environment.read_control.side_effect = lambda key: (copy.deepcopy(durable), '"etag"')
        self.rds.delete_db_instance.side_effect = lambda **kwargs: events.append("deleted")
        self.environment.snapshot_and_delete_database()
        self.assertEqual(events, ["verified", "saved", "deleted"])
        self.assertTrue(durable["snapshot"].startswith("ds2l-"))
        self.rds.delete_db_snapshot.assert_not_called()

    def test_previous_database_without_snapshot_cannot_be_replaced(self):
        self.environment.database.return_value = None
        self.environment.read_control.side_effect = [({"app": "app-image"}, "etag"), ({"ever_started": True, "snapshot": None}, "etag")]
        self.environment.deploy_stack = Mock()
        with self.assertRaisesRegex(RuntimeError, "empty replacement"):
            self.environment.start(with_gpu=False)
        self.environment.deploy_stack.assert_not_called()

    @patch("environment.time.sleep")
    @patch("environment.time.time", return_value=1000)
    def test_operator_waits_for_guard_then_acquires_and_releases_own_etag(self, clock, sleep):
        guard = {"action": "parked-rds-guard", "owner": "a1d60472-0b72-42df-807e-ef145405f35f", "expires": 1060}
        self.environment.read_control.side_effect = [(guard, "guard"), ({"owner": None}, "released")]
        self.environment.write_control.return_value = {"ETag": "operator"}
        with self.environment.lock("start"):
            self.assertEqual(self.environment.write_control.call_args.kwargs, {"IfMatch": "released"})
            self.assertEqual(self.environment.write_control.call_args.args[1]["action"], "start")
        sleep.assert_called_once()
        self.environment.write_control.assert_called_with("lock", {"owner": None}, IfMatch="operator")

    @patch("environment.time.sleep")
    @patch("environment.time.time", return_value=1000)
    def test_expired_guard_takeover_rechecks_winner_after_conditional_race(self, clock, sleep):
        guard = {"action": "parked-rds-guard", "owner": "a1d60472-0b72-42df-807e-ef145405f35f", "expires": 995}
        operator = {"action": "park", "owner": "other-operator", "started": "previous"}
        self.environment.read_control.side_effect = [(guard, "expired"), (operator, "winner")]
        self.environment.write_control.side_effect = ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        with self.assertRaisesRegex(RuntimeError, "locked by park"), self.environment.lock("start"):
            self.fail("must not enter the other operator's lock")
        self.assertEqual(self.environment.write_control.call_count, 1)
        self.assertEqual(self.environment.write_control.call_args.kwargs, {"IfMatch": "expired"})

    @patch("environment.time.time", return_value=1000)
    def test_only_recognized_guard_leases_can_expire(self, clock):
        valid = {"action": "parked-rds-guard", "owner": "a1d60472-0b72-42df-807e-ef145405f35f", "expires": 999}
        for fields in ({"action": "stop"}, {"owner": "not-a-uuid"}, {"expires": "999"}, {"expires": True}, {"expires": 6000}):
            with self.subTest(fields=fields):
                self.environment.read_control.return_value = ({**valid, **fields}, "held")
                with self.assertRaisesRegex(RuntimeError, "locked"), self.environment.lock("start"):
                    self.fail("invalid lease was acquired")
        self.environment.write_control.assert_not_called()

    @patch("standby.wake_database", side_effect=RuntimeError("wake interrupted"))
    def test_start_intent_is_durable_before_waking_retained_rds(self, wake):
        state = {"phase": "parked", "retained": {"gpu_instance": None, "db_resource": "original"},
                 "engine": "16.11", "kubernetes": "1.37", "ever_started": True}
        self.environment.database.return_value = {"DbiResourceId": "original", "DBInstanceStatus": "stopped"}
        self.environment.read_control.side_effect = [({"app": "image"}, "images"), (copy.deepcopy(state), "etag")]
        self.environment.write_control.side_effect = RuntimeError("could not save")
        with self.assertRaisesRegex(RuntimeError, "could not save"):
            self.environment.start(with_gpu=False)
        wake.assert_not_called()
        self.environment.read_control.side_effect = [({"app": "image"}, "images"), (copy.deepcopy(state), "etag")]
        self.environment.write_control.side_effect = None
        with self.assertRaisesRegex(RuntimeError, "wake interrupted"):
            self.environment.start(with_gpu=False)
        self.environment.write_control.assert_called_with("state", {**state, "phase": "starting"}, IfMatch="etag")
        wake.assert_called_once()

    def test_off_push_records_image_without_creating_compute(self):
        self.environment.read_control.return_value = ({}, "etag")
        self.environment.stack = Mock(return_value=None)
        self.environment.deploy_stack = Mock()
        self.environment.install_application = Mock()
        self.environment.drain = Mock()
        self.environment.publish("app", "example/ds2l-app@sha256:" + "a" * 64)
        self.environment.write_control.assert_called_once()
        self.environment.deploy_stack.assert_not_called()
        self.environment.install_application.assert_not_called()
        self.environment.drain.assert_not_called()

    def test_partial_push_never_creates_missing_compute(self):
        self.environment.read_control.return_value = ({}, "etag")
        self.environment.stack = Mock(side_effect=lambda component: None if component == "app" else {"StackStatus": "CREATE_COMPLETE"})
        self.environment.deploy_stack = Mock()
        with self.assertRaisesRegex(RuntimeError, "partially running"):
            self.environment.publish("app", "example/ds2l-app@sha256:" + "b" * 64)
        self.environment.deploy_stack.assert_not_called()

    def test_foundation_deletion_is_not_an_allowed_lifecycle_operation(self):
        with self.assertRaisesRegex(ValueError, "Persistent foundation"):
            self.environment.delete_stack("foundation")

    def test_upload_timeout_updates_only_an_existing_gateway(self):
        load_balancer = Mock()
        self.environment.clients["elbv2"] = load_balancer
        self.environment.configure_web_upload_timeout({})
        load_balancer.modify_load_balancer_attributes.assert_not_called()
        self.environment.configure_web_upload_timeout({"LoadBalancer": "managed-gateway-arn"})
        load_balancer.modify_load_balancer_attributes.assert_called_once_with(
            LoadBalancerArn="managed-gateway-arn", Attributes=[{"Key": "idle_timeout.timeout_seconds", "Value": "600"}])

    def test_gateway_waits_for_new_canary_deployment_and_rejects_rollback(self):
        ecs = Mock()
        self.environment.clients["ecs"] = ecs
        self.environment.foundation["Cluster"] = "cluster"
        ecs.list_service_deployments.return_value = {"serviceDeployments": [{"serviceDeploymentArn": "old", "createdAt": 1}]}
        self.assertFalse(self.environment.web_deployment_ready("gateway", {"old"}))
        ecs.describe_service_deployments.assert_not_called()
        ecs.list_service_deployments.return_value = {"serviceDeployments": [{"serviceDeploymentArn": "new", "createdAt": 2}]}
        ecs.describe_service_deployments.return_value = {"serviceDeployments": [{"status": "ROLLBACK_SUCCESSFUL"}]}
        with self.assertRaisesRegex(RuntimeError, "did not succeed"):
            self.environment.web_deployment_ready("gateway", {"old"})
        ecs.describe_service_deployments.return_value = {"serviceDeployments": [{"status": "SUCCESSFUL", "targetServiceRevision": {"runningTaskCount": 1}}]}
        self.assertTrue(self.environment.web_deployment_ready("gateway", {"old"}))

    def test_cpu_start_and_gpu_stop_keep_pending_jobs_unclaimed(self):
        self.environment.stack = Mock(return_value={"Parameters": [{"ParameterKey": "AppImage", "ParameterValue": "current-image"}]})
        self.environment.outputs = Mock(return_value={"DatabaseHost": "private-database"})
        self.environment.deploy_stack = Mock()
        self.environment.set_workers(False)
        component, parameters = self.environment.deploy_stack.call_args.args
        self.assertEqual(component, "app")
        self.assertEqual(parameters["AppImage"], "current-image")
        self.assertEqual(parameters["WorkerEnabled"], "false")

    @patch("environment.run")
    def test_mismatched_eks_image_is_rejected(self, run):
        import json
        self.environment.foundation["Cluster"] = "ds2l-ecs"
        ecs = Mock()
        self.environment.clients["ecs"] = ecs
        ecs.describe_services.return_value = {"services": [{"taskDefinition": "task-arn"}]}
        ecs.describe_task_definition.return_value = {"taskDefinition": {"containerDefinitions": [{"name": "app", "image": "expected@digest"}]}}
        run.return_value.stdout = json.dumps({"spec": {"template": {"spec": {"containers": [{"name": "app", "image": "other@digest"}]}}}})
        with self.assertRaisesRegex(RuntimeError, "expected image digest"):
            self.environment.verify_application_image("expected@digest")

    def test_snapshot_source_and_encryption_are_required(self):
        environment = Environment.__new__(Environment)
        environment.project = "ds2l"
        environment.clients = {"rds": self.rds}
        for source, encrypted, status in [("other-database", True, "available"), ("ds2l-database", False, "available"), ("ds2l-database", True, "creating")]:
            with self.subTest(source=source, encrypted=encrypted, status=status):
                self.rds.describe_db_snapshots.return_value = {"DBSnapshots": [{"DBInstanceIdentifier": source, "Encrypted": encrypted, "Status": status}]}
                with self.assertRaises(RuntimeError):
                    environment.verify_snapshot("snapshot")


class InfrastructureContractTests(unittest.TestCase):
    @patch("environment.run")
    def test_eks_installs_the_bundled_chart_before_applying_the_camera_configuration(self, run):
        environment = Environment.__new__(Environment)
        environment.project, environment.region = "ds2l", "ap-northeast-2"
        environment.kubeconfig = Mock()
        environment.outputs = Mock(return_value={"DatabaseHost": "database"})
        environment.foundation = {"DataBucket": "bucket", "AppSecret": "db", "OperationsSecret": "ops", "CameraSecret": "camera"}
        environment.install_application("app@sha256:image")
        commands = [invocation.args[0] for invocation in run.call_args_list]
        helm = [cmd for cmd in commands if cmd[0] == "helm"]
        self.assertEqual(len(helm), 1)
        self.assertEqual(helm[0][:4], ["helm", "upgrade", "--install", "secrets-provider-aws"])
        self.assertEqual(Path(helm[0][4]).name, "secrets-store-csi-driver-provider-aws-3.1.4.tgz")
        self.assertTrue(Path(helm[0][4]).is_file())
        self.assertEqual(commands[0], helm[0])
        self.assertIn("rollout", commands[-1])

    @patch("environment.CSI_CHART_SHA256", "unexpected")
    @patch("environment.run")
    def test_eks_rejects_a_chart_with_unexpected_contents_before_contacting_the_cluster(self, run):
        environment = Environment.__new__(Environment)
        environment.kubeconfig = Mock()
        with self.assertRaisesRegex(RuntimeError, "SHA-256"):
            environment.install_application("app@sha256:image")
        environment.kubeconfig.assert_not_called()
        run.assert_not_called()

    def test_regional_s3_gateway_uses_only_the_application_route_table(self):
        endpoint = BUILDERS["foundation"]()["Resources"]["S3GatewayEndpoint"]
        self.assertEqual(endpoint["Type"], "AWS::EC2::VPCEndpoint")
        props = endpoint["Properties"]
        self.assertEqual(props["VpcEndpointType"], "Gateway")
        self.assertEqual(props["VpcId"], {"Ref": "Vpc"})
        self.assertEqual(props["ServiceName"], {"Fn::Join": ["", ["com.amazonaws.", {"Ref": "AWS::Region"}, ".s3"]]})
        self.assertEqual(props["RouteTableIds"], [{"Ref": "PublicRoutes"}])
        self.assertNotIn("PolicyDocument", props)  # Preserve uploads and service-owned S3 buckets, including ECR layers.

    def test_gpu_registers_with_cloud_map_instead_of_editing_its_managed_zone(self):
        foundation = BUILDERS["foundation"]()
        gpu = BUILDERS["gpu"]()
        service = foundation["Resources"]["AiDiscovery"]["Properties"]
        self.assertEqual(service["Name"], "ai")
        self.assertEqual(service["NamespaceId"], {"Ref": "Namespace"})
        self.assertEqual(service["DnsConfig"]["DnsRecords"][0]["Type"], "A")
        instance = gpu["Resources"]["AiDns"]
        self.assertEqual(instance["Type"], "AWS::ServiceDiscovery::Instance")
        self.assertEqual(instance["Properties"]["ServiceId"], {"Ref": "AiDiscovery"})
        self.assertEqual(instance["Properties"]["InstanceAttributes"]["AWS_INSTANCE_IPV4"], {"Fn::GetAtt": ["Host", "PrivateIp"]})
        self.assertFalse(any(value["Type"] == "AWS::Route53::RecordSet" for value in gpu["Resources"].values()))

    def test_express_security_group_arn_is_converted_to_an_ec2_group_id(self):
        value = BUILDERS["web"]()["Resources"]["AppFromWeb"]["Properties"]["SourceSecurityGroupId"]
        def resolve(expression):
            if "Fn::GetAtt" in expression:
                return ["arn:aws:ec2:ap-northeast-2:189750306426:security-group/sg-0123456789abcdef0"]
            if "Fn::Split" in expression:
                separator, source = expression["Fn::Split"]
                return resolve(source).split(separator)
            index, source = expression["Fn::Select"]
            return resolve(source)[index]
        self.assertEqual(resolve(value), "sg-0123456789abcdef0")

    def test_public_gateway_requires_invited_team_members_and_secure_sessions(self):
        foundation = BUILDERS["foundation"]()["Resources"]
        self.assertTrue(foundation["TeamUsers"]["Properties"]["AdminCreateUserConfig"]["AllowAdminCreateUserOnly"])
        self.assertEqual(foundation["TeamUsers"]["DeletionPolicy"], "Retain")
        gateway = BUILDERS["web"]()["Resources"]["Gateway"]["Properties"]["PrimaryContainer"]
        settings = {item["Name"]: item["Value"] for item in gateway["Environment"]}
        self.assertEqual(settings["OAUTH2_PROXY_ALLOWED_GROUPS"], "team")
        self.assertEqual(settings["OAUTH2_PROXY_INSECURE_OIDC_SKIP_NONCE"], "false")
        self.assertEqual(settings["OAUTH2_PROXY_CODE_CHALLENGE_METHOD"], "S256")
        self.assertEqual(settings["OAUTH2_PROXY_COOKIE_SECURE"], "true")
        self.assertEqual(settings["OAUTH2_PROXY_UPSTREAM_TIMEOUT"], "600s")
        self.assertNotIn("OAUTH2_PROXY_PROXY_TIMEOUT", settings)
        self.assertNotIn("OAUTH2_PROXY_SKIP_AUTH_ROUTES", settings)
        self.assertNotIn("OAUTH2_PROXY_CLIENT_SECRET", settings)
        self.assertNotIn("OAUTH2_PROXY_COOKIE_SECRET", settings)
        self.assertEqual(len(gateway["Secrets"]), 2)

    def test_data_resources_survive_stack_deletion_and_have_no_expiration(self):
        foundation = BUILDERS["foundation"]()["Resources"]
        for key in ["DataBucket", "AdminSecret", "AppSecret", "OperationsSecret", "AppRepository", "AiRepository"]:
            self.assertEqual(foundation[key]["DeletionPolicy"], "Retain")
            self.assertEqual(foundation[key]["UpdateReplacePolicy"], "Retain")
        self.assertNotIn("LifecycleConfiguration", foundation["DataBucket"]["Properties"])
        self.assertNotIn("LifecyclePolicy", foundation["AppRepository"]["Properties"])
        self.assertEqual(BUILDERS["database"]()["Resources"]["Database"]["DeletionPolicy"], "Retain")

    def test_ingress_only_references_security_groups(self):
        for builder in BUILDERS.values():
            for value in builder()["Resources"].values():
                if value["Type"] == "AWS::EC2::SecurityGroupIngress":
                    self.assertIn("SourceSecurityGroupId", value["Properties"])
                    self.assertNotIn("CidrIp", value["Properties"])

    def test_only_ecs_runs_workers_and_eks_uses_secret_references(self):
        foundation = {"DataBucket": "bucket", "AppSecret": "app-secret-arn", "OperationsSecret": "ops-secret-arn"}
        manifest = resources("ds2l", "ap-northeast-2", foundation, "database.internal", "image@sha256:digest")
        deployment = next(item for item in manifest if item["kind"] == "Deployment")
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        env = {item["name"]: item["value"] for item in container["env"]}
        self.assertEqual(container["image"], "image@sha256:digest")
        self.assertEqual(env["AUTO_LABEL_WORKER_ENABLED"], "false")
        self.assertEqual(env["RECORDING_WORKER_ENABLED"], "false")
        self.assertNotIn("DB_PASSWORD", env)
        ecs = BUILDERS["app"]()["Resources"]["Task"]["Properties"]["ContainerDefinitions"][0]
        ecs_env = {item["Name"]: item["Value"] for item in ecs["Environment"]}
        self.assertEqual(ecs_env["AUTO_LABEL_WORKER_ENABLED"], {"Ref": "WorkerEnabled"})
        self.assertEqual(BUILDERS["app"]()["Parameters"]["WorkerEnabled"]["Default"], "false")
        self.assertEqual(ecs_env["RECORDING_WORKER_ENABLED"], {"Ref": "WorkerEnabled"})
        self.assertEqual(ecs_env["RECORDING_REMOTE_STORAGE"], "true")

    def test_camera_clients_use_the_private_endpoint_and_reference_the_token(self):
        foundation = {"DataBucket": "bucket", "AppSecret": "db", "OperationsSecret": "ops", "CameraSecret": "camera-secret-arn"}
        manifest = resources("ds2l", "ap-northeast-2", foundation, "db.internal", "image")
        deployment = next(resource for resource in manifest if resource["kind"] == "Deployment")
        env = {entry["name"]: entry["value"] for entry in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
        self.assertEqual(env["CAMERA_INGEST_URL"], "http://ai.ds2l.internal:8791")
        self.assertNotIn("CAMERA_INGEST_TOKEN", env)
        ecs = BUILDERS["app"]()["Resources"]["Task"]["Properties"]["ContainerDefinitions"][0]
        token = next(entry["Fn::If"] for entry in ecs["Secrets"] if "Fn::If" in entry)
        self.assertEqual(token[1]["Name"], "CAMERA_INGEST_TOKEN")
        self.assertEqual(token[1]["ValueFrom"]["Fn::Join"][1], [{"Ref": "CameraSecret"}, ":token::"])
        self.assertEqual(token[2], {"Ref": "AWS::NoValue"})


if __name__ == "__main__":
    unittest.main()
