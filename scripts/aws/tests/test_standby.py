from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from standby import park_environment, wake_database


class StandbyTests(unittest.TestCase):
    def setUp(self):
        self.env = Mock(project="ds2l")
        self.rds = Mock()
        self.env.clients = {"rds": self.rds}
        self.db = {"DBInstanceIdentifier": "ds2l-database", "DbiResourceId": "same-db",
                   "DBInstanceStatus": "available"}
        self.env.database.return_value = self.db
        self.env.outputs.return_value = {"GpuInstance": "same-host"}
        self.state = {"phase": "running", "web_enabled": True, "public_url": "previous"}
        self.env.read_control.side_effect = lambda _: (dict(self.state), "etag")
        self.env.write_control.side_effect = self.save

    def save(self, key, value, IfMatch):
        self.state.clear()
        self.state.update(value)

    @patch("standby.wait_for_database")
    def test_parking_keeps_instances_and_forgets_old_gateway(self, wait):
        park_environment(self.env)
        self.env.drain.assert_called_once()
        self.env.pause_gpu.assert_called_once()
        self.assertEqual(self.env.delete_stack.call_args_list, [call("web"), call("app"), call("eks")])
        self.rds.stop_db_instance.assert_called_once_with(DBInstanceIdentifier="ds2l-database")
        self.assertEqual(self.state["retained"], {"db_resource": "same-db", "gpu_instance": "same-host"})
        self.assertEqual(self.state["phase"], "parked")
        self.assertTrue(self.state["web_enabled"])
        self.assertNotIn("public_url", self.state)
        wait.assert_called_once_with(self.env, self.db, "stopped")

    @patch("standby.wait_for_database")
    def test_retry_after_partial_teardown_and_rds_automatic_restart(self, wait):
        self.env.delete_stack.side_effect = [None, RuntimeError("interrupted")]
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            park_environment(self.env)
        self.rds.stop_db_instance.assert_not_called()
        self.assertEqual(self.state["phase"], "parking")
        self.env.delete_stack.side_effect = None
        park_environment(self.env)
        self.env.drain.assert_called_once()
        self.rds.stop_db_instance.assert_called_once()
        self.db["DBInstanceStatus"] = "stopped"
        park_environment(self.env)
        self.rds.stop_db_instance.assert_called_once()
        self.db["DBInstanceStatus"] = "available"
        park_environment(self.env)
        self.assertEqual(self.rds.stop_db_instance.call_count, 2)

    def test_failed_drain_or_changed_identity_keeps_compute(self):
        self.env.drain.side_effect = RuntimeError("upload in progress")
        with self.assertRaisesRegex(RuntimeError, "upload"):
            park_environment(self.env)
        self.env.pause_gpu.assert_not_called()
        self.env.delete_stack.assert_not_called()
        self.db["DbiResourceId"] = "different-db"
        with self.assertRaisesRegex(RuntimeError, "retained GPU or database changed"):
            park_environment(self.env)
        self.rds.stop_db_instance.assert_not_called()

    @patch("standby.wait_for_database")
    def test_start_waits_for_same_database_and_only_requests_one_start(self, wait):
        for status in ("stopping", "stopped", "starting", "available"):
            self.db["DBInstanceStatus"] = status
            wait.reset_mock()
            self.rds.reset_mock()
            wake_database(self.env, self.db)
            self.assertEqual(self.rds.start_db_instance.call_count, int(status in ("stopping", "stopped")))
            self.assertEqual([c.args[-1] for c in wait.call_args_list],
                             {"stopping": ["stopped", "available"], "stopped": ["available"],
                              "starting": ["available"], "available": []}[status])
