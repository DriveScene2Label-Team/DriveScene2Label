"""Park the Seoul runtime while keeping its GPU host, EBS volumes and RDS instance."""


def verify_retained(state, database, env):
    if state.get("phase") in {"parking", "parked", "starting"} and state.get("retained"):
        retained = state["retained"]
        same_db = database and database.get("DbiResourceId") == retained["db_resource"]
        host = retained["gpu_instance"]
        if not same_db or (host and env.outputs("gpu").get("GpuInstance") != host):
            raise RuntimeError("The retained GPU or database changed; check the environment.")


def wait_for_database(env, original, target):
    from environment import wait_until

    def reached():
        current = env.database()
        if not current or current["DbiResourceId"] != original["DbiResourceId"]:
            raise RuntimeError("The retained database identity changed during a power transition.")
        return current["DBInstanceStatus"] == target

    wait_until(f"retained database to become {target}", reached, timeout=3600)


def wake_database(env, existing):
    if not existing or existing["DBInstanceStatus"] not in {"stopping", "stopped", "starting"}:
        return
    if existing["DBInstanceStatus"] == "stopping":
        wait_for_database(env, existing, "stopped")
    if existing["DBInstanceStatus"] != "starting":
        env.clients["rds"].start_db_instance(DBInstanceIdentifier=existing["DBInstanceIdentifier"])
    wait_for_database(env, existing, "available")


def park_environment(env):
    state, etag = env.read_control("state")
    database = env.database()
    if not database or database["DBInstanceIdentifier"] != env.project + "-database":
        raise RuntimeError("Parking requires the existing project database.")
    host = env.outputs("gpu").get("GpuInstance")
    identity = {"gpu_instance": host, "db_resource": database["DbiResourceId"]}
    verify_retained(state, database, env)
    if state.get("phase") not in {"parking", "parked"}:
        state.update(phase="parking", retained=identity)
        state.pop("standby_drained", None)
        env.write_control("state", state, IfMatch=etag)

    # Both application processes share the DB maintenance gate. Keep it closed until start().
    if not state.get("standby_drained"):
        if env.stack("app") or env.stack("eks"):
            env.drain()
        state, etag = env.read_control("state")
        state["standby_drained"] = True
        env.write_control("state", state, IfMatch=etag)
    if host:
        env.pause_gpu()
    for component in ("web", "app", "eks"):
        env.delete_stack(component)

    database = env.database()
    if not database or database["DbiResourceId"] != identity["db_resource"]:
        raise RuntimeError("The project database changed before stopping.")
    if database["DBInstanceStatus"] not in {"stopping", "stopped"}:
        if database["DBInstanceStatus"] != "available":
            wait_for_database(env, database, "available")
        env.clients["rds"].stop_db_instance(DBInstanceIdentifier=database["DBInstanceIdentifier"])
    wait_for_database(env, database, "stopped")
    state, etag = env.read_control("state")
    state["phase"] = "parked"
    # Remember that the team gateway was enabled so start() can recreate it at its new address.
    state.pop("public_url", None)
    state.pop("web_load_balancer", None)
    env.write_control("state", state, IfMatch=etag)
