"""EventBridge handler for the project's retained RDS instance. Also rendered as Lambda inline code."""
from datetime import datetime, timezone
import json
import os
import time
import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

ACTION = "parked-rds-guard"
LEASE_SECONDS = 120


def lease_expiry(lock, now):
    """Recognize only the short Lambda lease. Ordinary operator locks never expire."""
    if lock.get("action") != ACTION:
        return None
    try:
        owner = uuid.UUID(str(lock.get("owner")))
    except ValueError:
        return None
    expires = lock.get("expires")
    if str(owner) == lock["owner"] and type(expires) in (int, float) and 0 < expires <= now + LEASE_SECONDS + 5:
        return expires
    return None


def check_database(s3, rds, bucket, identifier):
    def read(key):
        response = s3.get_object(Bucket=bucket, Key=f"control/{key}.json")
        with response["Body"] as body:
            return json.load(body), response["ETag"]

    def write_lock(record, etag):
        return s3.put_object(Bucket=bucket, Key="control/lock.json", Body=json.dumps(record).encode(),
                             ContentType="application/json", ServerSideEncryption="AES256", IfMatch=etag)["ETag"]

    def retained_database():
        state, _ = read("state")
        if state.get("phase") == "parked":
            return state["retained"]["db_resource"]
        return None

    def status(physical_id):
        record = rds.describe_db_instances(DBInstanceIdentifier=identifier)["DBInstances"][0]
        if record["DBInstanceIdentifier"] != identifier or record["DbiResourceId"] != physical_id:
            raise RuntimeError("The parked database identity changed. Check the recovery record.")
        return record["DBInstanceStatus"]

    retained = retained_database()
    if not retained:
        return "not-parked"
    initial = status(retained)
    if initial != "available":
        return initial

    lock, etag = read("lock")
    now = time.time()
    if lock.get("owner"):
        expires = lease_expiry(lock, now)
        if expires is None or expires > now:
            return "operation-in-progress"
    owned = {"action": ACTION, "owner": str(uuid.uuid4()), "started": datetime.now(timezone.utc).isoformat(),
             "expires": now + LEASE_SECONDS}
    try:
        etag = write_lock(owned, etag)
    except ClientError as error:
        if error.response["Error"]["Code"] in ("PreconditionFailed", "ConditionalRequestConflict", "412", "409"):
            return "operation-in-progress"
        raise

    release = True
    try:
        if retained_database() != retained:
            return "park-changed"
        current = status(retained)
        if current != "available":
            return current
        # An uncertain Stop response may already be taking effect. Keep the bounded lease
        # until another Describe observes the transition, or let it expire after an error.
        release = False
        rds.stop_db_instance(DBInstanceIdentifier=identifier)
        for attempt in range(4):
            if attempt:
                time.sleep(2)
            if status(retained) in ("stopping", "stopped"):
                release = True
                return "stop-requested"
        raise RuntimeError("Stop was requested but its state change is not visible yet.")
    finally:
        if release:
            write_lock({"owner": None}, etag)


def handler(event, context):
    config = Config(connect_timeout=2, read_timeout=4, retries={"mode": "standard", "total_max_attempts": 1})
    result = check_database(boto3.client("s3", config=config), boto3.client("rds", config=config),
                            os.environ["CONTROL_BUCKET"], os.environ["DB_IDENTIFIER"])
    print(json.dumps({"result": result}))
    return {"result": result}
