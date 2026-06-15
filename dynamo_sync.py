# dynamo_sync.py
import json
from decimal import Decimal
import boto3
from botocore.exceptions import ClientError
from models import db, User, Group, GroupMembership, File, Message  # your models
from sqlalchemy import text

REGION = "ap-southeast-2"

# DynamoDB client
dynamo = boto3.resource("dynamodb", region_name=REGION)

# DynamoDB table names (MUST match SQLite)
TABLE_USERS = "users"
TABLE_GROUPS = "groups"
TABLE_MEMBERSHIPS = "group_memberships"
TABLE_FILES = "files"
TABLE_MESSAGES = "messages"
TABLE_FILE_LOGS = "file_activity_logs"   # used in app.py logs

# Convert Python → DynamoDB safe types
def to_dynamo_value(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    if isinstance(v, dict):
        return {k: to_dynamo_value(val) for k, val in v.items()}
    if isinstance(v, list):
        return [to_dynamo_value(x) for x in v]
    return v

def strip_none(d):
    return {k: v for k, v in d.items() if v is not None}

# ---- FAILED SYNC QUEUE (stores sync errors in SQLite) ----
def ensure_sync_queue():
    sql = """
    CREATE TABLE IF NOT EXISTS dynamo_sync_queue (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        table_name TEXT NOT NULL,
        action TEXT NOT NULL,
        key_json TEXT NOT NULL,
        item_json TEXT,
        created_at DATETIME DEFAULT (datetime('now'))
    );
    """
    with db.engine.connect() as conn:
        conn.execute(text(sql))

def enqueue_failed(table_name, action, key_dict, item_dict=None):
    ensure_sync_queue()
    with db.engine.connect() as conn:
        conn.execute(
            text("INSERT INTO dynamo_sync_queue (table_name, action, key_json, item_json) VALUES (:t,:a,:k,:i)"),
            {
                "t": table_name,
                "a": action,
                "k": json.dumps(key_dict),
                "i": json.dumps(item_dict) if item_dict else None
            }
        )
    print(f"[SYNC] Failed → queued: {table_name} {action} {key_dict}")

# ---- Generic Dynamo Operations ----
def dynamo_put(table_name, item_dict):
    table = dynamo.Table(table_name)
    try:
        table.put_item(Item=strip_none({k: to_dynamo_value(v) for k, v in item_dict.items()}))
        print(f"[SYNC] Put → {table_name} {item_dict['id']}")
        return True
    except Exception as e:
        print(f"[ERROR] Dynamo put error: {e}")
        enqueue_failed(table_name, "put", {"id": item_dict["id"]}, item_dict)
        return False

def dynamo_delete(table_name, key_dict):
    table = dynamo.Table(table_name)
    try:
        table.delete_item(Key=key_dict)
        print(f"[SYNC] Delete → {table_name} {key_dict['id']}")
        return True
    except Exception as e:
        print(f"[ERROR] Dynamo delete error: {e}")
        enqueue_failed(table_name, "delete", key_dict)
        return False

# ---- Model mappers ----
def map_user(u):
    return {
        "id": str(u.id),
        "email": u.email,
        "name": u.name,
        "role": u.role,
        "status": u.status,
        "contact": u.contact,
        "location": u.location,
        "profile_image": u.profile_image,
        "can_upload_private_files": bool(u.can_upload_private_files),
        "pwd_change_request": bool(u.pwd_change_request),
        "created_at": u.created_at.isoformat() if u.created_at else None
    }

def map_group(g):
    return {
        "id": str(g.id),
        "name": g.name,
        "description": g.description,
        "status": g.status,
        "created_by": str(g.created_by),
        "approved_by": str(g.approved_by) if g.approved_by else None,
        "created_at": g.created_at.isoformat() if g.created_at else None
    }

def map_membership(m):
    return {
        "id": str(m.id),
        "user_id": str(m.user_id),
        "group_id": str(m.group_id),
        "status": m.status,
        "created_at": m.created_at.isoformat() if m.created_at else None
    }

def map_file(f):
    return {
        "id": str(f.id),
        "group_id": str(f.group_id) if f.group_id else None,
        "uploader_id": str(f.uploader_id),
        "original_name": f.original_name,
        "stored_name": f.stored_name,
        "approved": bool(f.approved),
        "approved_by": str(f.approved_by) if f.approved_by else None,
        "uploaded_at": f.uploaded_at.isoformat() if f.uploaded_at else None
    }

def map_message(m):
    return {
        "id": str(m.id),
        "sender_id": str(m.sender_id),
        "receiver_id": str(m.receiver_id) if m.receiver_id else None,
        "group_id": str(m.group_id) if m.group_id else None,
        "file_id": str(m.file_id) if m.file_id else None,
        "body_enc": m.body_enc,
        "seen": bool(m.seen),
        "created_at": m.created_at.isoformat() if m.created_at else None
    }

# ---- Sync functions ----
def sync_user(u):
    return dynamo_put(TABLE_USERS, map_user(u))

def sync_group(g):
    return dynamo_put(TABLE_GROUPS, map_group(g))

def sync_membership(m):
    return dynamo_put(TABLE_MEMBERSHIPS, map_membership(m))

def sync_file(f):
    return dynamo_put(TABLE_FILES, map_file(f))

def sync_message(m):
    return dynamo_put(TABLE_MESSAGES, map_message(m))

def sync_user_delete(id):
    return dynamo_delete(TABLE_USERS, {"id": str(id)})

def sync_group_delete(id):
    return dynamo_delete(TABLE_GROUPS, {"id": str(id)})

def sync_membership_delete(id):
    return dynamo_delete(TABLE_MEMBERSHIPS, {"id": str(id)})

def sync_file_delete(id):
    return dynamo_delete(TABLE_FILES, {"id": str(id)})

def sync_message_delete(id):
    return dynamo_delete(TABLE_MESSAGES, {"id": str(id)})

# ---- Flush queue (retry failed syncs) ----
def flush_sync_queue():
    ensure_sync_queue()
    with db.engine.connect() as conn:
        rows = conn.execute(text("SELECT * FROM dynamo_sync_queue")).fetchall()

    for row in rows:
        pk = {"id": json.loads(row.key_json)["id"]}

        print(f"[RETRY] {row.table_name} {row.action} {pk}")

        if row.action == "delete":
            ok = dynamo_delete(row.table_name, pk)
        else:
            item = json.loads(row.item_json)
            ok = dynamo_put(row.table_name, item)

        if ok:
            with db.engine.connect() as conn:
                conn.execute(
                    text("DELETE FROM dynamo_sync_queue WHERE id=:id"),
                    {"id": row.id}
                )
            print("[RETRY] ✔ success")
        else:
            print("[RETRY] ❌ failed again")
