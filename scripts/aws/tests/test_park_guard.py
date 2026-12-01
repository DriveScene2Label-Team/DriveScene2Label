from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "infra/aws"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import parked_rds_guard as guard
from environment import Environment
from templates import BUILDERS, arn, join, name


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.s3, self.rds = Mock(), Mock()
        self.db = "ds2l-database"
        self.state = {"phase": "parked", "retained": {"db_resource": "db-physical"}}
        self.lock = {"owner": None}
        self.revision = 1
        self.s3.get_object.side_effect = self.read
        self.s3.put_object.side_effect = self.write
        self.rds.describe_db_instances.return_value = self.describe("available")

    def read(self, *, Bucket, Key):
        self.assertEqual(Bucket, "control-bucket")
        value = {"control/state.json": self.state, "control/lock.json": self.lock}[Key]
        return {"Body": BytesIO(json.dumps(value).encode()), "ETag": str(self.revision)}

    def write(self, *, Bucket, Key, Body, ContentType, ServerSideEncryption, IfMatch):
        self.assertEqual((Bucket, Key, IfMatch), ("control-bucket", "control/lock.json", str(self.revision)))
        self.assertEqual(ServerSideEncryption, "AES256")
        self.lock = json.loads(Body)
        self.revision += 1
        return {"ETag": str(self.revision)}

    def describe(self, status, physical="db-physical"):
        return {"DBInstances": [{"DBInstanceIdentifier": self.db, "DbiResourceId": physical, "DBInstanceStatus": status}]}

    def run_guard(self):
        return guard.check_database(self.s3, self.rds, "control-bucket", self.db)

    def test_available_parked_database_stopped_once_on_duplicate_delivery(self):
        self.rds.describe_db_instances.side_effect = [
            self.describe("available"), self.describe("available"), self.describe("stopping"), self.describe("stopped")]
        self.assertEqual(self.run_guard(), "stop-requested")
        self.assertEqual(self.run_guard(), "stopped")
        self.rds.stop_db_instance.assert_called_once_with(DBInstanceIdentifier=self.db)
        self.assertTrue(all(call.kwargs == {"DBInstanceIdentifier": self.db}
                            for call in self.rds.describe_db_instances.call_args_list))
        self.assertEqual(self.lock, {"owner": None})

    def test_other_phases_do_not_access_rds(self):
        for phase in ("starting", "parking", "running", "stopped", "snapshot-preserved", None):
            with self.subTest(phase=phase):
                self.state["phase"] = phase
                self.assertEqual(self.run_guard(), "not-parked")
        self.rds.describe_db_instances.assert_not_called()
        self.s3.put_object.assert_not_called()

    def test_replaced_db_fails_closed_with_or_without_lock(self):
        for before_lock in (True, False):
            with self.subTest(before_lock=before_lock):
                self.rds.describe_db_instances.side_effect = ([self.describe("available")] if not before_lock else []) + [
                    self.describe("available", "different-physical-db")]
                with self.assertRaisesRegex(RuntimeError, "identity changed"):
                    self.run_guard()
                self.assertEqual(self.lock, {"owner": None})
        self.rds.stop_db_instance.assert_not_called()

    def test_skips_active_manual_lock_and_lost_cas(self):
        self.lock = {"action": "start", "owner": "operator", "expires": 1}
        self.assertEqual(self.run_guard(), "operation-in-progress")
        self.s3.put_object.assert_not_called()
        self.lock = {"owner": None}
        self.s3.put_object.side_effect = ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.assertEqual(self.run_guard(), "operation-in-progress")
        self.rds.stop_db_instance.assert_not_called()

    def test_phase_changed_while_guard_was_acquiring_lock(self):
        def concurrent_start(**request):
            result = self.write(**request)
            self.state["phase"] = "starting"
            return result

        self.s3.put_object.side_effect = concurrent_start
        self.assertEqual(self.run_guard(), "park-changed")
        self.rds.stop_db_instance.assert_not_called()
        self.assertEqual(self.lock, {"owner": None})

    @patch.object(guard.time, "time", return_value=1000)
    def test_uncertain_stop_retains_only_short_lease_then_next_guard_can_recover(self, clock):
        self.rds.stop_db_instance.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.run_guard()
        self.assertEqual(guard.lease_expiry(self.lock, 1000), 1120)
        self.assertEqual(self.run_guard(), "operation-in-progress")
        clock.return_value = 1121
        self.rds.stop_db_instance.side_effect = None
        self.rds.describe_db_instances.side_effect = [
            self.describe("available"), self.describe("available"), self.describe("stopping")]
        self.assertEqual(self.run_guard(), "stop-requested")
        self.assertEqual(self.lock, {"owner": None})


class GuardTemplateTest(unittest.TestCase):
    def test_existing_foundation_installs_only_guard_and_preserves_it_on_stop(self):
        env = Environment.__new__(Environment)
        env.bucket = "ds2l-test-data"
        env.foundation = {"DataBucket": env.bucket}
        env.deploy_stack = Mock()
        env.install_park_guard()
        env.deploy_stack.assert_called_once_with("park-guard", {"DataBucket": env.bucket})
        with self.assertRaises(ValueError):
            env.delete_stack("park-guard")
        env.foundation = {}
        with self.assertRaisesRegex(RuntimeError, "foundation"):
            env.install_park_guard()

    def test_persistent_guard_is_small_and_scoped_to_project_db_and_controls(self):
        for builder in BUILDERS.values():
            self.assertLessEqual(len(json.dumps(builder()).encode()), 51200)
        res = BUILDERS["park-guard"]()["Resources"]
        self.assertEqual(len(res), 5)
        props = res["GuardFunction"]["Properties"]
        self.assertLess(props["Timeout"], guard.LEASE_SECONDS)
        self.assertNotIn("VpcConfig", props)
        self.assertEqual(props["Code"]["ZipFile"], Path(guard.__file__).read_text(encoding="utf-8"))
        statements = res["GuardRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        lookup = {action: stmt["Resource"] for stmt in statements for action in stmt["Action"]}
        self.assertEqual(set(lookup), {"s3:GetObject", "s3:PutObject", "rds:StopDBInstance", "rds:DescribeDBInstances",
                                       "logs:CreateLogStream", "logs:PutLogEvents"})
        self.assertEqual(lookup["rds:StopDBInstance"], arn("rds", join("db:", name("database"))))
        self.assertEqual(lookup["rds:DescribeDBInstances"], lookup["rds:StopDBInstance"])
        self.assertEqual(len(lookup["s3:GetObject"]), 2)
        self.assertIn("/control/lock.json", json.dumps(lookup["s3:PutObject"]))
        self.assertNotIn("*", json.dumps(lookup))
        self.assertEqual(res["GuardSchedule"]["Properties"]["ScheduleExpression"], "rate(30 minutes)")
        self.assertEqual(res["GuardInvoke"]["Properties"]["SourceArn"], {"Fn::GetAtt": ["GuardSchedule", "Arn"]})
