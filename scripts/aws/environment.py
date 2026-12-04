"""On-demand AWS environment with a team-authenticated public gateway. Use short-lived AWS credentials.

All mutations share a conditional S3 lock. Stop never deletes a database before
both an available encrypted snapshot and a durable recovery record exist.
"""
import argparse
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "infra" / "aws"))
from templates import BUILDERS
from kubernetes import resources as kubernetes_resources
from parked_rds_guard import lease_expiry
import standby

ACCOUNT = "189750306426"
REGION = "ap-northeast-2"
CSI_CHART = ROOT / "infra" / "aws" / "charts" / "secrets-store-csi-driver-provider-aws-3.1.4.tgz"
CSI_CHART_SHA256 = "09321996a1f4902301f105c8a71913cfb2108c9397256fe8705afbc6ffedee29"


def log(message):
    print(message, flush=True)


def run(arguments, **kwargs):
    # No shell interpolation and no secret values on the command line.
    return subprocess.run(arguments, check=True, text=True, **kwargs)


def wait_until(description, predicate, timeout=1800, interval=15):
    deadline = time.monotonic() + timeout
    next_log = 0
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        if time.monotonic() >= next_log:
            log("Waiting: " + description)
            next_log = time.monotonic() + 45
        time.sleep(interval)
    raise RuntimeError("Timed out: " + description + "; inspect status before retrying.")


class Environment:
    def __init__(self, project="ds2l", region=REGION):
        if region != REGION or not re.fullmatch(r"[a-z][a-z0-9-]{2,20}", project):
            raise ValueError("This environment is configured for Seoul (ap-northeast-2). Invalid region or project.")
        self.project, self.region = project, region
        session = boto3.Session(region_name=region)
        config = Config(retries={"mode": "standard", "max_attempts": 5}, connect_timeout=10, read_timeout=60)
        self.clients = {name: session.client(name, config=config) for name in
                        ["sts", "cloudformation", "s3", "rds", "ec2", "ecs", "eks", "ssm", "secretsmanager", "iam", "service-quotas",
                         "cognito-idp", "elbv2"]}
        identity = self.clients["sts"].get_caller_identity()
        self.identity_arn = identity["Arn"]
        if identity["Account"] != ACCOUNT:
            raise RuntimeError(f"Expected project account {ACCOUNT}, received {identity['Account']}; do not deploy in the management account.")
        self.foundation = self.outputs("foundation")
        self.bucket = f"{project}-{ACCOUNT}-{region}-data"

    def stack(self, component):
        try:
            return self.clients["cloudformation"].describe_stacks(StackName=f"{self.project}-{component}")["Stacks"][0]
        except ClientError as error:
            if error.response["Error"]["Code"] == "ValidationError" and "does not exist" in error.response["Error"]["Message"]:
                return None
            raise

    def outputs(self, component):
        stack = self.stack(component)
        return {item["OutputKey"]: item["OutputValue"] for item in stack.get("Outputs", [])} if stack else {}

    def deploy_stack(self, component, values):
        body = BUILDERS[component]()
        supplied = {"Project": self.project, **values}
        current = self.stack(component)
        gpu_identity = None
        if component == "gpu" and current and current["StackStatus"] != "ROLLBACK_COMPLETE":
            gpu_identity, _ = self.retained_gpu(current)
            # Re-resolving the SSM AMI default during an image release can replace
            # the EC2 host and its cached root disk. Existing hosts keep their AMI.
            body["Parameters"]["GpuAmi"] = {"Type": "AWS::EC2::Image::Id"}
            supplied["GpuAmi"] = self.gpu_instance(gpu_identity["instance"])["ImageId"]
        parameters = []
        for key, spec in body["Parameters"].items():
            if key in supplied:
                parameters.append({"ParameterKey": key, "ParameterValue": str(supplied[key])})
            elif "Default" not in spec:
                raise RuntimeError(f"Missing {component} parameter: {key}")
        request = {"StackName": f"{self.project}-{component}", "TemplateBody": json.dumps(body),
                   "Parameters": parameters, "Capabilities": ["CAPABILITY_NAMED_IAM"],
                   "Tags": [{"Key": "Project", "Value": self.project}]}
        if component not in ("foundation", "park-guard"):
            request["RoleARN"] = self.foundation["FormationRole"]
        client = self.clients["cloudformation"]
        if current and current["StackStatus"] == "ROLLBACK_COMPLETE" and component in ["app", "eks", "gpu", "web"]:
            # A failed first create has already rolled back all disposable resources.
            # Never automatically clear a database/foundation stack with retained data.
            self.delete_stack(component)
            current = None
        if current and current["StackStatus"] not in ["CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE", "IMPORT_COMPLETE"]:
            raise RuntimeError(f"{component}: {current['StackStatus']}; resolve the stack failure before retrying.")
        if gpu_identity:
            # Host also owns both EBS mappings and the camera volume attachment.
            # Fail closed on any host change; task/service image updates are allowed.
            request["StackPolicyDuringUpdateBody"] = json.dumps({"Statement": [
                {"Effect": "Allow", "Principal": "*", "Action": "Update:*", "Resource": "*"},
                {"Effect": "Deny", "Principal": "*", "Action": "Update:*", "Resource": "LogicalResourceId/Host"},
            ]})
        try:
            if not current:
                request["EnableTerminationProtection"] = component in ("foundation", "park-guard")
            (client.update_stack if current else client.create_stack)(**request)
        except ClientError as error:
            if "No updates are to be performed" in error.response["Error"]["Message"]:
                if gpu_identity:
                    self.verify_gpu_identity(gpu_identity)
                return self.outputs(component)
            raise
        def ready():
            state = self.stack(component)["StackStatus"]
            if state in ["CREATE_COMPLETE", "UPDATE_COMPLETE"]:
                return True
            if "FAILED" in state or "ROLLBACK" in state:
                events = client.describe_stack_events(StackName=request["StackName"])["StackEvents"]
                reasons = [f"{event['LogicalResourceId']}: {event.get('ResourceStatusReason', '')}" for event in events if "FAILED" in event["ResourceStatus"]]
                raise RuntimeError(f"{component} {state}: " + "; ".join(reasons[:5]))
            return False
        wait_until(component + " stack", ready, timeout=5400)
        if gpu_identity:
            self.verify_gpu_identity(gpu_identity)
        return self.outputs(component)

    def delete_stack(self, component):
        if component not in ["app", "gpu", "eks", "database", "web"]:
            raise ValueError("Persistent foundation cannot be deleted by lifecycle commands.")
        if not self.stack(component):
            return
        self.clients["cloudformation"].delete_stack(StackName=f"{self.project}-{component}", RoleARN=self.foundation["FormationRole"])
        def deleted():
            current = self.stack(component)
            if current and current["StackStatus"] == "DELETE_FAILED":
                raise RuntimeError(f"{component} deletion failed; inspect CloudFormation events.")
            return current is None
        wait_until(component + " deletion", deleted, timeout=5400)

    def read_control(self, key, optional=False):
        try:
            response = self.clients["s3"].get_object(Bucket=self.bucket, Key="control/" + key + ".json")
            return json.loads(response["Body"].read()), response["ETag"]
        except ClientError as error:
            if optional and error.response["Error"]["Code"] == "NoSuchKey":
                return None, None
            raise

    def write_control(self, key, data, **condition):
        return self.clients["s3"].put_object(Bucket=self.bucket, Key="control/" + key + ".json",
            Body=json.dumps(data).encode(), ContentType="application/json", ServerSideEncryption="AES256", **condition)

    @contextmanager
    def lock(self, action):
        owner = str(uuid.uuid4())

        def acquire():
            current, etag = self.read_control("lock")
            if current.get("owner"):
                now = time.time()
                expires = lease_expiry(current, now)
                if expires is None:
                    raise RuntimeError(f"Environment is locked by {current.get('action')} since {current.get('started')}. Check that run before manually recovering the lock.")
                if expires > now:
                    return None
            try:
                return self.write_control("lock", {"owner": owner, "action": action, "started": datetime.now(timezone.utc).isoformat()}, IfMatch=etag)
            except ClientError as error:
                if error.response["Error"]["Code"] in ("PreconditionFailed", "ConditionalRequestConflict", "412", "409"):
                    return None  # The guard or another operator changed this ETag. Inspect its new owner first.
                raise

        result = wait_until("the short RDS guard lease to finish", acquire, timeout=125, interval=2)
        try:
            yield
        finally:
            self.write_control("lock", {"owner": None}, IfMatch=result["ETag"])

    def bootstrap(self, camera=None):
        ec2 = self.clients["ec2"]
        zones = sorted(item["Location"] for page in ec2.get_paginator("describe_instance_type_offerings").paginate(
            LocationType="availability-zone", Filters=[{"Name": "instance-type", "Values": ["g6.2xlarge"]}]) for item in page["InstanceTypeOfferings"])
        if len(zones) < 2:
            raise RuntimeError("Two available AZs are required; g6.2xlarge offering not found.")
        providers = self.clients["iam"].list_open_id_connect_providers()["OpenIDConnectProviderList"]
        provider = next((item["Arn"] for item in providers if item["Arn"].endswith("/token.actions.githubusercontent.com")), "")
        if ":assumed-role/" not in self.identity_arn:
            raise RuntimeError("Bootstrap using the project's administrator role, not root or long-lived IAM user keys.")
        role_name = self.identity_arn.split(":assumed-role/", 1)[1].split("/", 1)[0]
        operator_role = self.clients["iam"].get_role(RoleName=role_name)["Role"]["Arn"]
        values = {"AzA": zones[0], "AzB": zones[1], "ExistingOidcProviderArn": provider, "OperatorRole": operator_role}
        current = self.stack("foundation")
        if current:
            # Do not reinterpret our own OIDC provider as external on a subsequent bootstrap.
            values.update({item["ParameterKey"]: item["ParameterValue"] for item in current["Parameters"]})
        if camera is not None and any(values.get(key, "") != value for key, value in camera.items()):
            # Enabling the feature adds IAM grants and private ingress. Existing web tasks
            # keep their current environment until redeployed. Never rebind a live GPU.
            affected = ["gpu", "app", "eks"] if values.get("CameraSecret") else ["gpu"]
            if any(self.stack(component) for component in affected):
                raise RuntimeError("Stop the runtime before changing the camera volume, broker image or secret.")
            if camera["CameraSecret"]:
                if not camera["CameraSecret"].startswith(f"arn:aws:secretsmanager:{self.region}:{ACCOUNT}:secret:"):
                    raise ValueError("Use a camera secret in the same project account and region.")
                self.verify_camera_volume(camera["CameraVolumeId"], values["AzA"])
            values.update(camera)
        self.foundation = self.deploy_stack("foundation", values)
        for key, value in [("state", {"ever_started": False, "snapshot": None}), ("images", {}), ("lock", {"owner": None})]:
            existing, _ = self.read_control(key, optional=True)
            if existing is None:
                self.write_control(key, value, IfNoneMatch="*")
        self.install_park_guard()
        log(json.dumps({"region": self.region, "account": ACCOUNT, "role": self.foundation["GithubRole"], "bucket": self.bucket}))

    def install_park_guard(self):
        if self.foundation.get("DataBucket") != self.bucket:
            raise RuntimeError("Bootstrap the project foundation before installing its parked RDS guard.")
        self.deploy_stack("park-guard", {"DataBucket": self.bucket})

    def database(self):
        try:
            return self.clients["rds"].describe_db_instances(DBInstanceIdentifier=self.project + "-database")["DBInstances"][0]
        except self.clients["rds"].exceptions.DBInstanceNotFoundFault:
            return None

    def verify_snapshot(self, identifier):
        snapshot = self.clients["rds"].describe_db_snapshots(DBSnapshotIdentifier=identifier)["DBSnapshots"][0]
        if snapshot["Status"] != "available" or not snapshot.get("Encrypted") or snapshot["DBInstanceIdentifier"] != self.project + "-database":
            raise RuntimeError("Recovery snapshot is not available, encrypted, or from this project database.")
        return snapshot

    def snapshot_and_delete_database(self):
        database = self.database()
        if not database:
            state, _ = self.read_control("state")
            if state["ever_started"]:
                if not state.get("snapshot"):
                    raise RuntimeError("Database is missing without a recovery snapshot. Refusing to proceed.")
                self.verify_snapshot(state["snapshot"])
            return
        identifier = self.project + "-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
        self.clients["rds"].create_db_snapshot(DBInstanceIdentifier=database["DBInstanceIdentifier"], DBSnapshotIdentifier=identifier,
            Tags=[{"Key": "Project", "Value": self.project}])
        wait_until("encrypted database snapshot", lambda: self.clients["rds"].describe_db_snapshots(
            DBSnapshotIdentifier=identifier)["DBSnapshots"][0]["Status"] == "available", timeout=7200)
        self.verify_snapshot(identifier)
        state, etag = self.read_control("state")
        state.update(snapshot=identifier, ever_started=True, phase="snapshot-preserved", engine=database["EngineVersion"])
        self.write_control("state", state, IfMatch=etag)
        saved, _ = self.read_control("state")
        if saved.get("snapshot") != identifier:
            raise RuntimeError("Snapshot recovery pointer was not persisted; database will not be deleted.")
        # A separate, verified manual snapshot already exists. It is never deleted here.
        self.clients["rds"].delete_db_instance(DBInstanceIdentifier=database["DBInstanceIdentifier"], SkipFinalSnapshot=True,
                                              DeleteAutomatedBackups=True)
        wait_until("database deletion", lambda: self.database() is None, timeout=7200)

    def nodes(self):
        return [instance for page in self.clients["ec2"].get_paginator("describe_instances").paginate(Filters=[
            {"Name": "tag:Project", "Values": [self.project]}, {"Name": "instance-state-name", "Values": ["running"]},
            {"Name": "instance.group-id", "Values": [self.foundation["NodeSecurityGroup"]]}])
                for reservation in page["Reservations"] for instance in reservation["Instances"]]

    def node(self):
        def available():
            identifiers = {item["InstanceId"] for item in self.nodes()}
            managed = self.clients["ssm"].describe_instance_information(Filters=[{"Key": "PingStatus", "Values": ["Online"]}])["InstanceInformationList"]
            return next((item["InstanceId"] for item in managed if item["InstanceId"] in identifiers), None)
        return wait_until("SSM-managed EKS CPU node", available, timeout=900)

    @contextmanager
    def tunnel(self, host, port):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            local_port = listener.getsockname()[1]
        arguments = ["aws", "ssm", "start-session", "--region", self.region, "--target", self.node(),
                     "--document-name", "AWS-StartPortForwardingSessionToRemoteHost", "--parameters",
                     json.dumps({"host": [host], "portNumber": [str(port)], "localPortNumber": [str(local_port)]})]
        process = subprocess.Popen(arguments, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            def ready():
                if process.poll() is not None:
                    raise RuntimeError("SSM tunnel exited. Check Session Manager plugin, IAM and managed node connectivity.")
                try:
                    with socket.create_connection(("127.0.0.1", local_port), timeout=1):
                        return True
                except OSError:
                    return False
            wait_until("private SSM tunnel", ready, timeout=60, interval=1)
            yield local_port
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def kubeconfig(self):
        run(["aws", "eks", "update-kubeconfig", "--region", self.region, "--name", self.project + "-eks"], stdout=subprocess.DEVNULL)

    def secret(self, key):
        return json.loads(self.clients["secretsmanager"].get_secret_value(SecretId=self.foundation[key])["SecretString"])

    def initialize_database(self):
        import psycopg
        from psycopg import sql
        host = self.outputs("database")["DatabaseHost"]
        admin, app = self.secret("AdminSecret"), self.secret("AppSecret")
        with tempfile.TemporaryDirectory(prefix="ds2l-db-") as directory, self.tunnel(host, 5432) as port:
            certificate = Path(directory) / "rds.pem"
            with urllib.request.urlopen("https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem", timeout=30) as response:
                certificate.write_bytes(response.read())
            with psycopg.connect(host=host, hostaddr="127.0.0.1", port=port, dbname="drivescene", user=admin["username"],
                    password=admin["password"], sslmode="verify-full", sslrootcert=str(certificate), autocommit=True) as connection:
                connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
                role = connection.execute("SELECT rolsuper FROM pg_roles WHERE rolname=%s", (app["username"],)).fetchone()
                if role and role[0]:
                    raise RuntimeError("The application role has superuser privileges; check the configured application identity.")
                # New login roles default to NOSUPERUSER. RDS administrators cannot alter that attribute on an existing role.
                verb = "ALTER" if role else "CREATE"
                connection.execute(sql.SQL(verb + " ROLE {} LOGIN PASSWORD {} NOCREATEDB NOCREATEROLE").format(
                    sql.Identifier(app["username"]), sql.Literal(app["password"])))
                connection.execute(sql.SQL("GRANT CONNECT ON DATABASE drivescene TO {}").format(sql.Identifier(app["username"])))
                connection.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(sql.Identifier(app["username"])))

    def install_application(self, image):
        if hashlib.sha256(CSI_CHART.read_bytes()).hexdigest() != CSI_CHART_SHA256:
            raise RuntimeError(f"Bundled EKS Secrets Store chart failed SHA-256 verification: {CSI_CHART.name}")
        self.kubeconfig()
        run(["helm", "upgrade", "--install", "secrets-provider-aws", str(CSI_CHART),
             "--namespace", "kube-system", "--wait", "--timeout", "10m"])
        resources = kubernetes_resources(self.project, self.region, self.foundation, self.outputs("database")["DatabaseHost"], image)
        for resource in resources:
            run(["kubectl", "apply", "-f", "-"], input=json.dumps(resource))
        run(["kubectl", "-n", "drivescene", "rollout", "status", "deployment/backend", "--timeout=600s"])

    def verify_application_image(self, expected):
        service = self.clients["ecs"].describe_services(cluster=self.foundation["Cluster"], services=[self.project + "-app"])["services"][0]
        task = self.clients["ecs"].describe_task_definition(taskDefinition=service["taskDefinition"])["taskDefinition"]
        ecs_image = next(item["image"] for item in task["containerDefinitions"] if item["name"] == "app")
        deployment = json.loads(run(["kubectl", "-n", "drivescene", "get", "deployment", "backend", "-o", "json"], capture_output=True).stdout)
        eks_image = next(item["image"] for item in deployment["spec"]["template"]["spec"]["containers"] if item["name"] == "app")
        if ecs_image != expected or eks_image != expected:
            raise RuntimeError("ECS and EKS do not both reference the expected image digest; keeping writes blocked.")

    @contextmanager
    def app_connections(self):
        with ExitStack() as context:
            urls = []
            if self.stack("app"):
                service = self.clients["ecs"].describe_services(cluster=self.foundation["Cluster"], services=[self.project + "-app"])["services"][0]
                if service["runningCount"] != 1 or service["pendingCount"] != 0 or len(service["deployments"]) != 1:
                    raise RuntimeError("ECS must have exactly one stable app process before drain; wait for deployment stability.")
                port = context.enter_context(self.tunnel(f"app.{self.project}.internal", 8080))
                urls.append(f"http://127.0.0.1:{port}")
            if self.stack("eks"):
                self.kubeconfig()
                pods = json.loads(run(["kubectl", "-n", "drivescene", "get", "pods", "-l", "app=backend", "-o", "json"], capture_output=True).stdout)
                # Check every process so local active-write counters cannot miss a replica.
                for pod in pods["items"]:
                    if pod["status"].get("phase") == "Succeeded":
                        continue
                    with socket.socket() as listener:
                        listener.bind(("127.0.0.1", 0))
                        local_port = listener.getsockname()[1]
                    process = subprocess.Popen(["kubectl", "-n", "drivescene", "port-forward", "pod/" + pod["metadata"]["name"],
                        f"{local_port}:8080", "--address=127.0.0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    context.callback(process.wait, timeout=10)
                    context.callback(process.terminate)
                    base = f"http://127.0.0.1:{local_port}"
                    wait_until("Kubernetes port forwarding", lambda: self.http_ready(base + "/"), timeout=60, interval=1)
                    urls.append(base)
            yield urls

    @staticmethod
    def http_ready(url):
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                return response.status == 200
        except (urllib.error.URLError, TimeoutError, OSError):
            return False

    def operations(self, url, operation=""):
        request = urllib.request.Request(url + "/internal/operations" + operation,
            method="POST" if operation else "GET", headers={"X-Operations-Token": self.secret("OperationsSecret")["token"]})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)

    def drain(self):
        with self.app_connections() as urls:
            if not urls and self.stack("app"):
                raise RuntimeError("Cannot prove the application drained; keeping the database.")
            for url in urls:
                self.operations(url, "/quiesce")
            def idle():
                states = [self.operations(url) for url in urls]
                return all(state["maintenance"] and state["activeWrites"] == 0 and state["runningLabels"] == 0
                           and state["runningRecordings"] == 0 for state in states)
            wait_until("active uploads, edits and model jobs to drain", idle, timeout=7500, interval=10)

    def resume(self):
        with self.app_connections() as urls:
            if not urls:
                raise RuntimeError("No application to resume.")
            for url in urls:
                self.operations(url, "/resume")

    def verify_camera_volume(self, volume_id, zone, instance=None):
        volumes = self.clients["ec2"].describe_volumes(VolumeIds=[volume_id])["Volumes"]
        if len(volumes) != 1:
            raise RuntimeError("Camera EBS volume was not found.")
        volume = volumes[0]
        tags = {tag["Key"]: tag["Value"] for tag in volume.get("Tags", [])}
        if not (volume["Encrypted"] and volume["AvailabilityZone"] == zone and tags.get("Project") == self.project
                and tags.get("Purpose") == "camera-ingest" and not volume.get("MultiAttachEnabled")):
            raise RuntimeError("Expected a dedicated encrypted single-attach EBS volume in the GPU AZ tagged Project and Purpose=camera-ingest.")
        if volume["State"] == "available" and not volume["Attachments"]:
            return
        attachments = volume["Attachments"]
        if not (instance and len(attachments) == 1 and attachments[0]["InstanceId"] == instance and attachments[0]["State"] == "attached"):
            raise RuntimeError("Camera EBS volume is already attached to another host or is transitioning.")
        self.verify_camera_attachment(instance, volume_id)

    def verify_camera_attachment(self, instance, volume_id):
        reservations = self.clients["ec2"].describe_instances(InstanceIds=[instance])["Reservations"]
        mappings = [m["Ebs"] for r in reservations for host in r["Instances"]
                    for m in host["BlockDeviceMappings"] if m.get("Ebs", {}).get("VolumeId") == volume_id]
        if len(mappings) != 1 or mappings[0].get("DeleteOnTermination") is not False:
            raise RuntimeError("Cannot verify camera disk retention on termination; keeping the GPU stack.")

    def gpu_instance(self, host):
        reservations = self.clients["ec2"].describe_instances(InstanceIds=[host])["Reservations"]
        instances = [item for group in reservations for item in group["Instances"] if item["InstanceId"] == host]
        if len(instances) != 1 or instances[0]["State"]["Name"] not in ("running", "pending", "stopping", "stopped"):
            raise RuntimeError("The GPU stack's original EC2 instance is unavailable. No replacement will be created.")
        return instances[0]

    def retained_gpu(self, stack):
        if stack["StackStatus"] not in ("CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE"):
            raise RuntimeError("Wait for the GPU stack to finish its current operation before switching power.")
        outputs = {item["OutputKey"]: item["OutputValue"] for item in stack["Outputs"]}
        host, service = outputs["GpuInstance"], outputs["AiService"]
        instance = self.gpu_instance(host)
        disks = {m["DeviceName"]: m["Ebs"]["VolumeId"] for m in instance["BlockDeviceMappings"]
                 if m.get("Ebs", {}).get("Status") == "attached"}
        if instance.get("RootDeviceType") != "ebs" or instance["RootDeviceName"] not in disks:
            raise RuntimeError("The original GPU root EBS disk must be attached before switching power.")
        camera_disk = next((p["ParameterValue"] for p in stack["Parameters"] if p["ParameterKey"] == "CameraVolumeId"), "")
        if camera_disk:
            self.verify_camera_attachment(host, camera_disk)
            if camera_disk not in disks.values():
                raise RuntimeError("The camera EBS attachment has not finished.")
        # A stack's physical ID changes on an intentional full teardown. A retry of
        # this pause/resume cycle must keep both its original host and its disks.
        state, _ = self.read_control("state")
        marker = state.get("gpu_power", {})
        identity = {"stack": stack["StackId"], "instance": host, "disks": disks}
        if marker.get("stack") == identity["stack"] and marker.get("paused") and marker != {**identity, "paused": True}:
            raise RuntimeError("The paused GPU instance or its EBS volumes changed. Inspect the stack before resuming.")
        return identity, service

    def record_gpu_power(self, identity, paused):
        state, etag = self.read_control("state")
        marker = {**identity, "paused": paused}
        if state.get("gpu_power") != marker:
            state["gpu_power"] = marker
            self.write_control("state", state, IfMatch=etag)

    def verify_gpu_identity(self, expected):
        current, _ = self.retained_gpu(self.stack("gpu"))
        if current != expected:
            raise RuntimeError("The GPU host or its EBS volumes changed during deployment; keeping workers disabled.")

    def gpu_service(self, service):
        result = self.clients["ecs"].describe_services(cluster=self.foundation["Cluster"], services=[service])
        if result.get("failures") or len(result["services"]) != 1 or result["services"][0]["status"] != "ACTIVE":
            raise RuntimeError("The GPU stack's ECS service is unavailable.")
        current = result["services"][0]
        if current["desiredCount"] not in (0, 1):
            raise RuntimeError("Expected a single-GPU service with desired count 0 or 1.")
        return current

    def pause_gpu(self):
        stack = self.stack("gpu")
        if not stack:
            log("GPU stack is absent. No GPU to pause.")
            return
        identity, service = self.retained_gpu(stack)
        host = identity["instance"]
        current = self.gpu_service(service)
        self.record_gpu_power(identity, True)
        ecs, cluster = self.clients["ecs"], self.foundation["Cluster"]
        if current["desiredCount"]:
            ecs.update_service(cluster=cluster, service=service, desiredCount=0)
        def idle():
            current = self.gpu_service(service)
            if current["desiredCount"] or current["runningCount"] or current["pendingCount"]:
                return False
            # Service counts can reach zero while a task is still in its stop grace period.
            for status in ("RUNNING", "STOPPED"):
                for page in ecs.get_paginator("list_tasks").paginate(cluster=cluster, serviceName=service, desiredStatus=status):
                    if page["taskArns"]:
                        details = ecs.describe_tasks(cluster=cluster, tasks=page["taskArns"])
                        if details.get("failures") or any(task["lastStatus"] != "STOPPED" for task in details["tasks"]):
                            return False
            return True
        wait_until("all GPU tasks to finish stopping", idle, timeout=900)
        ec2 = self.clients["ec2"]
        state = self.gpu_instance(host)["State"]["Name"]
        if state == "pending":
            ec2.get_waiter("instance_running").wait(InstanceIds=[host])
            state = "running"
        if state == "running":
            ec2.stop_instances(InstanceIds=[host])
        if state != "stopped":
            ec2.get_waiter("instance_stopped").wait(InstanceIds=[host])
        self.retained_gpu(stack)
        log(f"Paused GPU {host}, preserving EBS volumes {', '.join(identity['disks'].values())}.")

    def resume_gpu(self):
        stack = self.stack("gpu")
        if not stack:
            raise RuntimeError("No retained GPU stack to resume. Use gpu-start to create one.")
        identity, service = self.retained_gpu(stack)
        host = identity["instance"]
        ec2, ecs, cluster = self.clients["ec2"], self.clients["ecs"], self.foundation["Cluster"]
        state = self.gpu_instance(host)["State"]["Name"]
        if state == "stopping":
            ec2.get_waiter("instance_stopped").wait(InstanceIds=[host])
            state = "stopped"
        if state == "stopped":
            ec2.start_instances(InstanceIds=[host])
        if state != "running":
            ec2.get_waiter("instance_running").wait(InstanceIds=[host])
        agents = wait_until("the original GPU host to reconnect to ECS", lambda: ecs.list_container_instances(
            cluster=cluster, status="ACTIVE", filter=f"ec2InstanceId == {host} and agentConnected == true")["containerInstanceArns"], timeout=900)
        if self.gpu_service(service)["desiredCount"] == 0:
            ecs.update_service(cluster=cluster, service=service, desiredCount=1)
        def healthy():
            current = self.gpu_service(service)
            if current["desiredCount"] != 1 or current["runningCount"] != 1 or current["pendingCount"] or len(current["deployments"]) != 1:
                return False
            if current["deployments"][0].get("rolloutState") != "COMPLETED":
                return False
            tasks = ecs.list_tasks(cluster=cluster, serviceName=service, desiredStatus="RUNNING")["taskArns"]
            if len(tasks) != 1:
                return False
            details = ecs.describe_tasks(cluster=cluster, tasks=tasks)["tasks"]
            return (len(details) == 1 and details[0].get("containerInstanceArn") in agents and
                    details[0]["lastStatus"] == "RUNNING" and details[0]["healthStatus"] == "HEALTHY")
        wait_until("healthy AI service on the original GPU host", healthy, timeout=1800)
        self.retained_gpu(stack)
        self.record_gpu_power(identity, False)
        log(f"Resumed GPU {host} with its original EBS volumes and healthy AI task.")

    def gpu_paused(self, stack):
        identity, service = self.retained_gpu(stack)
        state, _ = self.read_control("state")
        marker = state.get("gpu_power", {})
        preserved = marker.get("stack") == stack["StackId"] and marker.get("paused")
        return preserved or self.gpu_instance(identity["instance"])["State"]["Name"] != "running" or self.gpu_service(service)["desiredCount"] == 0

    def switch_gpu(self, running):
        if not self.stack("app") or not self.stack("gpu"):
            raise RuntimeError("These actions require existing application and GPU stacks. Use start after park.")
        self.drain()
        if running:
            try:
                images, _ = self.read_control("images")
                if not images.get("ai"):
                    raise RuntimeError("Publish an AI image before resuming the GPU.")
                self.gpu_start(images["ai"])
                state, etag = self.read_control("state")
                state["ai_image"] = images["ai"]
                self.write_control("state", state, IfMatch=etag)
            except Exception:
                self.set_workers(False)
                self.resume()
                raise
            self.set_workers(True)
            self.resume()
        else:
            self.set_workers(False)
            try:
                self.pause_gpu()
            finally:
                self.resume()

    def stop_gpu(self):
        stack = self.stack("gpu")
        if not stack:
            return
        params = {item["ParameterKey"]: item["ParameterValue"] for item in stack.get("Parameters", [])}
        if params.get("CameraVolumeId") and stack.get("StackStatus") != "ROLLBACK_COMPLETE":
            outputs = {item["OutputKey"]: item["OutputValue"] for item in stack["Outputs"]}
            ecs, ec2 = self.clients["ecs"], self.clients["ec2"]
            cluster, service = self.foundation["Cluster"], outputs["AiService"]
            host = outputs["GpuInstance"]
            self.verify_camera_attachment(host, params["CameraVolumeId"])
            ecs.update_service(cluster=cluster, service=service, desiredCount=0)
            def idle():
                states = ecs.describe_services(cluster=cluster, services=[service])["services"]
                return len(states) == 1 and all(states[0][key] == 0 for key in ["desiredCount", "runningCount", "pendingCount"])
            wait_until("camera worker and broker shutdown", idle, timeout=900)
            # A normal EC2 stop unmounts the ext4 filesystem before CloudFormation detaches the external volume.
            ec2.stop_instances(InstanceIds=[host])
            ec2.get_waiter("instance_stopped").wait(InstanceIds=[host])
        self.delete_stack("gpu")

    def gpu_start(self, image):
        existing = self.stack("gpu")
        identity = None
        if existing and existing["StackStatus"] != "ROLLBACK_COMPLETE":
            identity, _ = self.retained_gpu(existing)
        state, _ = self.read_control("state")
        restoring = state.get("phase") == "starting" and state.get("retained", {}).get("gpu_instance")
        if identity and (restoring or self.gpu_paused(existing)):
            self.resume_gpu()
        if identity and any(p["ParameterKey"] == "AiImage" and p["ParameterValue"] == image for p in existing["Parameters"]):
            self.verify_gpu_model()
            return
        if not identity:
            quota = self.clients["service-quotas"].get_service_quota(ServiceCode="ec2", QuotaCode="L-DB2E81BA")["Quota"]["Value"]
            if quota < 8:
                raise RuntimeError(f"Seoul G/VT On-Demand quota is {quota} vCPU; g6.2xlarge needs at least 8. Approval is required before GPU start.")
        if self.foundation.get("CameraVolumeId"):
            ec2 = self.clients["ec2"]
            zone = ec2.describe_subnets(SubnetIds=[self.foundation["PublicA"]])["Subnets"][0]["AvailabilityZone"]
            self.verify_camera_volume(self.foundation["CameraVolumeId"], zone, self.outputs("gpu").get("GpuInstance"))
        self.deploy_stack("gpu", {**self.foundation, "AiImage": image})
        if identity:
            self.verify_gpu_identity(identity)
        if self.foundation.get("CameraVolumeId"):
            self.verify_camera_attachment(self.outputs("gpu")["GpuInstance"], self.foundation["CameraVolumeId"])
        self.verify_gpu_model()

    def verify_gpu_model(self):
        with self.tunnel(f"ai.{self.project}.internal", 8000) as port:
            wait_until("GPU model readiness", lambda: self.http_ready(f"http://127.0.0.1:{port}/health"), timeout=3600, interval=15)

    def deploy_application_stack(self, image, workers=None):
        if workers is None:
            current = self.stack("app")
            parameters = {item["ParameterKey"]: item["ParameterValue"] for item in current.get("Parameters", [])} if current else {}
            # Legacy deployments did not have this parameter. Fail safe when GPU is off.
            workers = parameters.get("WorkerEnabled", "true" if self.stack("gpu") else "false") == "true"
        self.deploy_stack("app", {**self.foundation, **self.outputs("database"), "AppImage": image,
                                  "WorkerEnabled": "true" if workers else "false"})

    def set_workers(self, enabled):
        current = self.stack("app")
        if not current:
            raise RuntimeError("Application must be running before changing its worker state.")
        image = next(item["ParameterValue"] for item in current["Parameters"] if item["ParameterKey"] == "AppImage")
        self.deploy_application_stack(image, workers=enabled)

    def start(self, with_gpu=True):
        images, _ = self.read_control("images")
        if not images.get("app") or (with_gpu and not images.get("ai")):
            raise RuntimeError("Publish the required application/model image using the release workflow before start.")
        if with_gpu:
            quota = self.clients["service-quotas"].get_service_quota(ServiceCode="ec2", QuotaCode="L-DB2E81BA")["Quota"]["Value"]
            if quota < 8:
                raise RuntimeError("GPU quota not approved. Use start with GPU=false for CPU validation.")
        state, etag = self.read_control("state")
        existing = self.database()
        standby.verify_retained(state, existing, self)
        snapshot = state.get("snapshot") or ""
        if not existing and state["ever_started"] and not snapshot:
            raise RuntimeError("Previous database has no recovery snapshot; refusing to create an empty replacement.")
        if snapshot and not existing:
            self.verify_snapshot(snapshot)
        if not state.get("engine"):
            versions = self.clients["rds"].describe_db_engine_versions(Engine="postgres", DefaultOnly=False)["DBEngineVersions"]
            supported = [item["EngineVersion"] for item in versions if item["EngineVersion"].startswith("16.") and item["Status"] == "available"]
            state["engine"] = max(supported, key=lambda version: tuple(map(int, version.split("."))))
        if not state.get("kubernetes"):
            versions = self.clients["eks"].describe_cluster_versions(includeAll=False)["clusterVersions"]
            standard = [item["clusterVersion"] for item in versions if item["status"].upper().replace("-", "_") == "STANDARD_SUPPORT"]
            state["kubernetes"] = max(standard, key=lambda version: tuple(map(int, version.split("."))))
        state["phase"] = "starting"
        # Mark before creation, so an interrupted start can never silently reset data later.
        state["ever_started"] = True
        self.write_control("state", state, IfMatch=etag)
        standby.wake_database(self, existing)
        self.deploy_stack("database", {**self.foundation, "EngineVersion": state["engine"], "Snapshot": snapshot})
        self.deploy_stack("eks", {**self.foundation, "KubernetesVersion": state["kubernetes"]})
        self.initialize_database()
        if with_gpu:
            self.gpu_start(images["ai"])
        self.deploy_application_stack(images["app"], workers=with_gpu)
        self.install_application(images["app"])
        self.verify_application_image(images["app"])
        self.resume()
        if state.get("web_enabled"):
            self.web_start()
        state, etag = self.read_control("state")
        state.update(phase="running", app_image=images["app"], ai_image=images.get("ai") if with_gpu else None)
        state.pop("retained", None)
        state.pop("standby_drained", None)
        self.write_control("state", state, IfMatch=etag)
        self.status()

    def stop(self):
        if self.stack("app") or self.stack("eks"):
            self.drain()
        self.delete_stack("web")
        self.delete_stack("app")
        if self.stack("eks"):
            self.kubeconfig()
            run(["kubectl", "-n", "drivescene", "delete", "deployment", "backend", "--ignore-not-found=true", "--wait=true", "--timeout=300s"])
        self.stop_gpu()
        self.snapshot_and_delete_database()
        self.delete_stack("database")
        self.delete_stack("eks")
        remaining = self.running_resources()
        if any(remaining.values()):
            wait_until("all runtime resources removed", lambda: not any(self.running_resources().values()), timeout=900)
        state, etag = self.read_control("state")
        state["phase"] = "stopped"
        self.write_control("state", state, IfMatch=etag)
        log("Stopped. S3, ECR, secrets and verified database snapshots are retained without automatic expiration.")

    def publish(self, component, image):
        expected = self.foundation["AppRepository" if component == "app" else "AiRepository"]
        if not re.fullmatch(re.escape(expected) + r"@sha256:[0-9a-f]{64}", image):
            raise ValueError("Only an immutable image digest in this project's ECR repository is accepted.")
        paused = False
        if component == "ai":
            gpu = self.stack("gpu")
            paused = bool(gpu and gpu["StackStatus"] != "ROLLBACK_COMPLETE" and self.gpu_paused(gpu))
        images, etag = self.read_control("images")
        previous = images.get(component)
        images[component] = image
        self.write_control("images", images, IfMatch=etag)
        if paused:
            log("GPU is paused. AI image recorded for the next start or gpu-resume; compute remains stopped.")
            return
        # A failed first creation leaves a stack shell after removing its compute.
        # Only an explicit start may delete that shell and recreate the runtime.
        def runtime_stack(name):
            stack = self.stack(name)
            return stack if stack and stack["StackStatus"] != "ROLLBACK_COMPLETE" else None
        if component == "app":
            runtime, eks = runtime_stack("app"), runtime_stack("eks")
            if bool(runtime) != bool(eks):
                raise RuntimeError("Image recorded, but the environment is only partially running. Repair with start/stop; push will not create missing compute.")
        else:
            runtime = gpu if gpu and gpu["StackStatus"] != "ROLLBACK_COMPLETE" else None
        if not runtime:
            log("Environment/component is off. Image recorded; no compute resources created.")
            return
        self.drain()
        try:
            if component == "app":
                self.deploy_application_stack(image)
                self.install_application(image)
                self.verify_application_image(image)
                self.configure_web_upload_timeout(self.outputs("web"))
            else:
                self.gpu_start(image)
        except Exception:
            if previous:
                log("Deployment failed; restoring the previous image while writes remain blocked.")
                if component == "app":
                    self.deploy_application_stack(previous)
                    self.install_application(previous)
                    self.verify_application_image(previous)
                else:
                    self.gpu_start(previous)
                images[component] = previous
                self.write_control("images", images)
                self.resume()
            raise
        self.resume()
        state, etag = self.read_control("state")
        state[component + "_image"] = image
        self.write_control("state", state, IfMatch=etag)

    def configure_web_upload_timeout(self, web):
        if web:
            self.clients["elbv2"].modify_load_balancer_attributes(LoadBalancerArn=web["LoadBalancer"],
                Attributes=[{"Key": "idle_timeout.timeout_seconds", "Value": "600"}])

    def web_start(self):
        if not self.stack("app"):
            raise RuntimeError("Start the private application before enabling its public gateway.")
        if "TeamUsers" not in self.foundation:
            raise RuntimeError("Run bootstrap to provision the persistent Cognito team directory first.")
        web = self.deploy_stack("web", self.foundation)
        self.configure_web_upload_timeout(web)
        endpoint = web["Endpoint"]
        endpoint = endpoint if endpoint.startswith("https://") else "https://" + endpoint
        endpoint = endpoint.rstrip("/")
        cognito = self.clients["cognito-idp"]
        client = cognito.describe_user_pool_client(UserPoolId=self.foundation["TeamUsers"], ClientId=web["WebClient"])["UserPoolClient"]
        secret_client = self.clients["secretsmanager"]
        secret = json.loads(secret_client.get_secret_value(SecretId=self.foundation["WebSecret"])["SecretString"])
        if secret.get("client_secret") != client["ClientSecret"]:
            secret["client_secret"] = client["ClientSecret"]
            secret_client.put_secret_value(SecretId=self.foundation["WebSecret"], SecretString=json.dumps(secret))
        # This API replaces omitted fields. Preserve every writable field from Describe.
        writable = set(cognito.meta.service_model.operation_model("UpdateUserPoolClient").input_shape.members)
        request = {key: value for key, value in client.items() if key in writable}
        request.update(CallbackURLs=[endpoint + "/oauth2/callback"], LogoutURLs=[endpoint + "/"], DefaultRedirectURI=endpoint + "/oauth2/callback")
        cognito.update_user_pool_client(**request)
        ecs = self.clients["ecs"]
        previous = {item["serviceDeploymentArn"] for item in self.web_deployments(web["WebService"])}
        ecs.update_service(cluster=self.foundation["Cluster"], service=web["WebService"], forceNewDeployment=True)
        wait_until("authenticated HTTPS gateway", lambda: self.web_deployment_ready(web["WebService"], previous), timeout=1200)
        state, etag = self.read_control("state")
        state.update(web_enabled=True, public_url=endpoint, web_load_balancer=web["LoadBalancer"])
        self.write_control("state", state, IfMatch=etag)
        log("Team login URL: " + endpoint)

    def web_deployment_ready(self, service_arn, previous):
        ecs = self.clients["ecs"]
        created = [item for item in self.web_deployments(service_arn) if item["serviceDeploymentArn"] not in previous]
        if not created:
            return False
        current = max(created, key=lambda item: item["createdAt"])["serviceDeploymentArn"]
        deployment = ecs.describe_service_deployments(serviceDeploymentArns=[current])["serviceDeployments"][0]
        status = deployment["status"]
        if status in ["ROLLBACK_REQUESTED", "ROLLBACK_IN_PROGRESS", "ROLLBACK_SUCCESSFUL", "ROLLBACK_FAILED", "STOPPED"]:
            raise RuntimeError("Public gateway deployment did not succeed: " + status)
        return status == "SUCCESSFUL" and deployment["targetServiceRevision"]["runningTaskCount"] > 0

    def web_deployments(self, service_arn):
        request = {"cluster": self.foundation["Cluster"], "service": service_arn}
        deployments = []
        while True:
            page = self.clients["ecs"].list_service_deployments(**request)
            deployments.extend(page["serviceDeployments"])
            if not page.get("nextToken"):
                return deployments
            request["nextToken"] = page["nextToken"]

    def running_resources(self):
        instances = [instance["InstanceId"] for page in self.clients["ec2"].get_paginator("describe_instances").paginate(Filters=[
            {"Name": "tag:Project", "Values": [self.project]},
            {"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped", "shutting-down"]}])
            for reservation in page["Reservations"] for instance in reservation["Instances"]]
        tasks = self.clients["ecs"].list_tasks(cluster=self.foundation["Cluster"])["taskArns"] if self.foundation else []
        state, _ = self.read_control("state")
        load_balancers = []
        if state.get("web_load_balancer"):
            load_balancers = [item["LoadBalancerArn"] for page in self.clients["elbv2"].get_paginator("describe_load_balancers").paginate()
                             for item in page["LoadBalancers"] if item["LoadBalancerArn"] == state["web_load_balancer"]]
        return {"instances": instances, "tasks": tasks, "database": bool(self.database()), "eks": bool(self.stack("eks")),
                "web": bool(self.stack("web")), "load_balancers": load_balancers}

    def status(self):
        result = {"account": ACCOUNT, "region": self.region, "foundation": bool(self.foundation),
                  "resources": self.running_resources(),
                  "stacks": {key: (self.stack(key) or {}).get("StackStatus", "absent") for key in ["app", "gpu", "database", "eks", "web", "park-guard"]},
                  "gpu_vcpu_quota": self.clients["service-quotas"].get_service_quota(ServiceCode="ec2", QuotaCode="L-DB2E81BA")["Quota"]["Value"]}
        if self.foundation:
            result["recovery"], _ = self.read_control("state")
        log(json.dumps(result, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["bootstrap", "install-park-guard", "start", "park", "stop", "status", "gpu-start", "gpu-stop", "gpu-pause", "gpu-resume", "publish", "web-start"])
    parser.add_argument("--project", default=os.environ.get("DS2L_PROJECT", "ds2l"))
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", REGION))
    parser.add_argument("--without-gpu", action="store_true")
    parser.add_argument("--component", choices=["app", "ai"], default="app")
    parser.add_argument("--image")
    parser.add_argument("--camera-secret", help="Bootstrap only: existing Secrets Manager ARN with token and password JSON keys")
    parser.add_argument("--camera-volume-id", help="Bootstrap only: dedicated encrypted EBS disk in the GPU AZ")
    parser.add_argument("--camera-broker-image", help="Bootstrap only: RabbitMQ image pinned by SHA-256 digest")
    parser.add_argument("--disable-camera", action="store_true", help="Bootstrap only: disable camera services and retain the external EBS disk")
    args = parser.parse_args()
    camera = {"CameraSecret": args.camera_secret, "CameraVolumeId": args.camera_volume_id, "CameraBrokerImage": args.camera_broker_image}
    if any(camera.values()) or args.disable_camera:
        if args.action != "bootstrap" or (args.disable_camera and any(camera.values())) or (not args.disable_camera and not all(camera.values())):
            parser.error("Use bootstrap with all three --camera-* options, or bootstrap --disable-camera.")
        if args.disable_camera:
            camera = dict.fromkeys(camera, "")
    else:
        camera = None
    environment = Environment(args.project, args.region)
    if args.action == "bootstrap":
        environment.bootstrap(camera)
    elif args.action == "install-park-guard":
        environment.install_park_guard()
    elif args.action == "status":
        environment.status()
    else:
        if not environment.foundation:
            raise RuntimeError("Run bootstrap in the project account before lifecycle actions.")
        with environment.lock(args.action):
            if args.action == "web-start":
                environment.web_start()
            elif args.action == "start":
                environment.start(with_gpu=not args.without_gpu)
            elif args.action == "park":
                standby.park_environment(environment)
            elif args.action in ("gpu-pause", "gpu-resume"):
                environment.switch_gpu(args.action == "gpu-resume")
            elif args.action == "stop":
                environment.stop()
            elif args.action == "publish":
                if not args.image:
                    raise ValueError("publish requires --image repository@sha256:digest")
                environment.publish(args.component, args.image)
            elif args.action == "gpu-start":
                images, _ = environment.read_control("images")
                if not images.get("ai") or not environment.stack("app"):
                    raise RuntimeError("Start the application and publish the GPU image first.")
                environment.drain()
                environment.gpu_start(images["ai"])
                environment.set_workers(True)
                environment.resume()
            elif args.action == "gpu-stop":
                environment.drain()
                environment.set_workers(False)
                environment.stop_gpu()
                environment.resume()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Never dump SDK/SQL request arguments containing credentials.
        if isinstance(error, (ClientError, RuntimeError, ValueError)):
            log(f"ERROR ({type(error).__name__}): {error}")
        else:
            log(f"ERROR ({type(error).__name__}): operation failed; inspect service events. Sensitive request details suppressed.")
        sys.exit(1)
