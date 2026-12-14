import json
from contextlib import contextmanager
from pathlib import Path


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS runs (
        run_id CHAR(32) PRIMARY KEY,
        case_id VARCHAR(64) NOT NULL,
        output_dir TEXT NOT NULL,
        status VARCHAR(32) NOT NULL,
        plan_version INT NOT NULL DEFAULT 1,
        last_sequence INT NOT NULL DEFAULT 0,
        result JSON
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS tasks (
        run_id CHAR(32) NOT NULL,
        task_id VARCHAR(64) NOT NULL,
        role VARCHAR(32) NOT NULL,
        plan_version INT NOT NULL,
        status VARCHAR(20) NOT NULL,
        artifact TEXT,
        PRIMARY KEY (run_id, task_id),
        FOREIGN KEY (run_id) REFERENCES runs(run_id)
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS messages (
        run_id CHAR(32) NOT NULL,
        event_sequence INT NOT NULL,
        message_id VARCHAR(64),
        payload JSON NOT NULL,
        PRIMARY KEY (run_id, event_sequence),
        UNIQUE KEY unique_submission (run_id, message_id),
        FOREIGN KEY (run_id) REFERENCES runs(run_id)
    ) ENGINE=InnoDB""",
)


class StorageError(RuntimeError):
    pass


class MySQLStore:
    def __init__(self, config_path: Path):
        try:
            import pymysql
        except ImportError as error:
            raise StorageError("Install the project requirements to use MySQL.") from error
        try:
            settings = dict(
                line.split("=", 1) for line in config_path.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            )
            self.password = settings["CIFIX_MYSQL_PASSWORD"]
            self.port = int(settings.get("CIFIX_MYSQL_PORT", "3307"))
        except (OSError, ValueError, KeyError) as error:
            raise StorageError("Could not load the local CIFix MySQL configuration.") from error
        self.driver = pymysql

    @contextmanager
    def transaction(self):
        try:
            with self.driver.connect(
                host="127.0.0.1", port=self.port, user="cifix_app", password=self.password,
                database="cifix", charset="utf8mb4", cursorclass=self.driver.cursors.DictCursor,
                connect_timeout=5, read_timeout=10, write_timeout=10,
            ) as connection:
                try:
                    with connection.cursor() as cursor:
                        yield cursor
                    connection.commit()
                except BaseException:
                    connection.rollback()
                    raise
        except self.driver.MySQLError as error:
            raise StorageError(f"CIFix MySQL operation failed (driver code {error.args[0]}).") from error

    def initialize(self) -> None:
        with self.transaction() as cursor:
            for statement in SCHEMA:
                cursor.execute(statement)

    def start(self, run_id: str, case: str, output: Path) -> None:
        with self.transaction() as cursor:
            cursor.execute(
                "INSERT INTO runs (run_id, case_id, output_dir, status) VALUES (%s, %s, %s, 'running')",
                (run_id, case, str(output)),
            )

    @staticmethod
    def lock_run(cursor, run_id: str) -> dict:
        cursor.execute("SELECT * FROM runs WHERE run_id = %s FOR UPDATE", (run_id,))
        row = cursor.fetchone()
        if row is None or row["status"] != "running":
            raise StorageError("Only an active CIFix run can accept events.")
        return row

    @staticmethod
    def append(cursor, row: dict, role: str, action: str, details: dict, message_id: str | None = None) -> dict:
        run_id = row["run_id"]
        sequence = row["last_sequence"] + 1
        event = {"sequence": sequence, "role": role, "action": action,
                 "plan_version": row["plan_version"], **details}
        cursor.execute(
            "INSERT INTO messages (run_id, event_sequence, message_id, payload) VALUES (%s, %s, %s, %s)",
            (run_id, sequence, message_id, json.dumps(event, ensure_ascii=False)),
        )
        cursor.execute("UPDATE runs SET last_sequence = %s WHERE run_id = %s", (sequence, run_id))
        return event

    def record(self, run_id: str, role: str, action: str, details: dict) -> dict:
        with self.transaction() as cursor:
            row = self.lock_run(cursor, run_id)
            return self.append(cursor, row, role, action, details)

    def dispatch(self, run_id: str, tasks: dict[str, str], action: str, details: dict) -> dict:
        with self.transaction() as cursor:
            row = self.lock_run(cursor, run_id)
            cursor.executemany(
                "INSERT INTO tasks (run_id, task_id, role, plan_version, status) VALUES (%s, %s, %s, %s, 'running')",
                [(run_id, task_id, role, row["plan_version"]) for task_id, role in tasks.items()],
            )
            return self.append(cursor, row, "supervisor", action, details)

    def receive(self, run_id: str, result) -> dict:
        with self.transaction() as cursor:
            row = self.lock_run(cursor, run_id)
            cursor.execute("SELECT 1 FROM messages WHERE run_id = %s AND message_id = %s",
                           (run_id, result.message_id))
            duplicate = cursor.fetchone() is not None
            if duplicate:
                action = "duplicate_ignored"
            elif result.plan_version != row["plan_version"]:
                action = "stale_result_rejected"
            else:
                cursor.execute(
                    """UPDATE tasks SET status = 'succeeded', artifact = %s
                       WHERE run_id = %s AND task_id = %s AND role = %s AND plan_version = %s
                         AND status = 'running'""",
                    (result.artifact, run_id, result.task_id, result.role, result.plan_version),
                )
                action = "task_result_accepted" if cursor.rowcount == 1 else "invalid_task_result_rejected"
            return self.append(cursor, row, result.role, action, {
                "message_id": result.message_id, "task_id": result.task_id, "artifact": result.artifact,
                "submitted_plan_version": result.plan_version,
            }, None if duplicate else result.message_id)

    def replan(self, run_id: str, evidence: str) -> dict:
        with self.transaction() as cursor:
            row = self.lock_run(cursor, run_id)
            row["plan_version"] += 1
            cursor.execute("UPDATE runs SET plan_version = %s WHERE run_id = %s",
                           (row["plan_version"], run_id))
            cursor.execute("UPDATE tasks SET status = 'cancelled' WHERE run_id = %s AND status = 'running'",
                           (run_id,))
            return self.append(cursor, row, "supervisor", "plan_updated", {"evidence": evidence})

    def finish(self, run_id: str, result: dict) -> dict:
        with self.transaction() as cursor:
            row = self.lock_run(cursor, run_id)
            cursor.execute("UPDATE tasks SET status = 'cancelled' WHERE run_id = %s AND status = 'running'",
                           (run_id,))
            cursor.execute("UPDATE runs SET status = %s, result = %s WHERE run_id = %s",
                           (result["status"], json.dumps(result, ensure_ascii=False), run_id))
            return self.append(cursor, row, "supervisor", "run_finished", {"status": result["status"]})

    def inspect(self, run_id: str) -> dict:
        with self.transaction() as cursor:
            cursor.execute("SELECT * FROM runs WHERE run_id = %s", (run_id,))
            row = cursor.fetchone()
            if row is None:
                raise StorageError("CIFix run ID not found.")
            cursor.execute("SELECT task_id, role, plan_version, status, artifact FROM tasks WHERE run_id = %s "
                           "ORDER BY plan_version, task_id", (run_id,))
            tasks = cursor.fetchall()
            cursor.execute("SELECT payload FROM messages WHERE run_id = %s ORDER BY event_sequence", (run_id,))
            events = [json.loads(message["payload"]) for message in cursor.fetchall()]
        row["result"] = json.loads(row["result"]) if row["result"] else None
        return {"run": row, "tasks": tasks, "events": events}
