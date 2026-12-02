import hashlib
import json
import os
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
MENU_FILE = DATA_DIR / "menu.json"
RECORDS_FILE = DATA_DIR / "records.json"
GAME_STATE_DB = DATA_DIR / "game-state.sqlite3"
MAX_RECORDS = 20
MAX_SAVED_GAME_STATES = 20
_record_lock = threading.Lock()


def load_menu():
    try:
        with MENU_FILE.open("r", encoding="utf-8") as file:
            menu = json.load(file)
    except FileNotFoundError:
        raise ValueError("找不到 data/menu.json；請確認遊戲設定檔案存在。")
    except json.JSONDecodeError as error:
        raise ValueError(f"data/menu.json 格式錯誤：{error}") from error

    if not isinstance(menu, dict):
        raise ValueError("data/menu.json 格式錯誤：根節點必須為物件。")
    labels = menu.get("metric_labels")
    initial = menu.get("initial_metrics")
    required = {"budget_remaining", "problem_improvement", "satisfaction", "fairness"}
    if not isinstance(labels, dict) or not isinstance(initial, dict):
        raise ValueError("data/menu.json 格式錯誤：缺少指標名稱或初始值。")
    if set(labels) != required or set(initial) != required:
        raise ValueError("data/menu.json 格式錯誤：指標欄位不完整。")
    if any(isinstance(value, bool) or not isinstance(value, int) for value in initial.values()):
        raise ValueError("data/menu.json 格式錯誤：初始值必須為整數。")
    return menu


def load_records():
    if not RECORDS_FILE.exists():
        RECORDS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with RECORDS_FILE.open("w", encoding="utf-8") as file:
            json.dump([], file, ensure_ascii=False)
        return []
    try:
        with RECORDS_FILE.open("r", encoding="utf-8") as file:
            records = json.load(file)
    except json.JSONDecodeError as error:
        raise ValueError(f"data/records.json 格式錯誤：{error}") from error
    if not isinstance(records, list):
        raise ValueError("data/records.json 格式錯誤：根節點必須為陣列。")
    return records[-MAX_RECORDS:]


def save_record(record):
    with _record_lock:
        records = load_records()
        record_ids = {item.get("record_id") for item in records if isinstance(item, dict)}
        if record.get("record_id") not in record_ids:
            records.append(record)
            records = records[-MAX_RECORDS:]
            with RECORDS_FILE.open("w", encoding="utf-8") as file:
                json.dump(records, file, ensure_ascii=False, indent=2)


def record_archive_key(record):
    record_id = record.get("record_id") if isinstance(record, dict) else None
    if isinstance(record_id, str) and record_id:
        return f"id:{record_id}"
    serialized = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    return f"legacy:{fingerprint}"


def delete_record(archive_key):
    with _record_lock:
        records = load_records()
        record_index = next(
            (
                index for index, record in enumerate(records)
                if record_archive_key(record) == archive_key
            ),
            None,
        )
        if record_index is None:
            return False
        records.pop(record_index)
        with RECORDS_FILE.open("w", encoding="utf-8") as file:
            json.dump(records, file, ensure_ascii=False, indent=2)
        return True


def clear_records():
    with _record_lock:
        records = load_records()
        with RECORDS_FILE.open("w", encoding="utf-8") as file:
            json.dump([], file, ensure_ascii=False, indent=2)
        return len(records)


def _game_state_connection(db_path):
    database_path = Path(db_path)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=5)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS game_states (
            flow_id TEXT PRIMARY KEY,
            state_json TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        )
        """
    )
    return connection


def save_game_state(flow_id, state, db_path=GAME_STATE_DB):
    if not isinstance(flow_id, str) or not flow_id:
        raise ValueError("無法保存遊戲進度：流程識別碼無效。")
    if not isinstance(state, dict):
        raise ValueError("無法保存遊戲進度：狀態必須為物件。")

    state_json = json.dumps(state, ensure_ascii=False)
    with closing(_game_state_connection(db_path)) as connection:
        with connection:
            connection.execute(
                """
                INSERT INTO game_states (flow_id, state_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(flow_id) DO UPDATE SET
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (flow_id, state_json, int(time.time())),
            )
            connection.execute(
                """
                DELETE FROM game_states
                WHERE flow_id != ? AND flow_id NOT IN (
                    SELECT flow_id FROM game_states
                    ORDER BY updated_at DESC
                    LIMIT ?
                )
                """,
                (flow_id, MAX_SAVED_GAME_STATES - 1),
            )


def load_game_state(flow_id, db_path=GAME_STATE_DB):
    if not isinstance(flow_id, str) or not flow_id:
        return None

    with closing(_game_state_connection(db_path)) as connection:
        row = connection.execute(
            "SELECT state_json FROM game_states WHERE flow_id = ?",
            (flow_id,),
        ).fetchone()
    if row is None:
        return None

    try:
        state = json.loads(row[0])
    except json.JSONDecodeError as error:
        raise ValueError("已保存的遊戲進度格式錯誤，無法載入。") from error
    if not isinstance(state, dict):
        raise ValueError("已保存的遊戲進度格式錯誤：根節點必須為物件。")
    return state


def delete_game_state(flow_id, db_path=GAME_STATE_DB):
    if not isinstance(flow_id, str) or not flow_id:
        return

    with closing(_game_state_connection(db_path)) as connection:
        with connection:
            connection.execute(
                "DELETE FROM game_states WHERE flow_id = ?",
                (flow_id,),
            )
