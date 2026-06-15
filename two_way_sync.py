"""
Full TWO-WAY SYNC between SQLite <-> DynamoDB
Your tables:
  users
  groups
  group_memberships
  files
  messages
  file_activity_logs
"""

import sqlite3
import boto3
from decimal import Decimal
from datetime import datetime
from botocore.exceptions import ClientError

SQLITE_PATH = "app.db"
REGION = "us-east-1"

TABLES = [
    "users",
    "groups",
    "group_memberships",
    "files",
    "messages",
    "file_activity_logs"
]

def ts():
    return datetime.now().strftime("[%Y-%m-%d %H:%M:%S]")

# -------------------------------
# TYPE CONVERSION HELPERS
# -------------------------------

def to_dynamo(v):
    """Convert Python values to DynamoDB compatible values"""
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    if isinstance(v, bytes):
        return v.decode("utf-8", errors="ignore")
    return v

def to_sqlite(v):
    """Convert DynamoDB values back to Python"""
    if isinstance(v, Decimal):
        try:
            return int(v)
        except:
            return float(v)
    return v

# Convert SQLite row → dict
def sqlite_row_to_dict(cursor, row):
    return {cursor.description[i][0]: row[i] for i in range(len(row))}

# Convert DynamoDB item → dict for SQLite
def dynamo_item_to_sql_dict(item):
    return {k: to_sqlite(v) for k, v in item.items()}

# -------------------------------
# DYNAMO → SQLITE SYNC (PULL)
# -------------------------------

def pull_from_dynamo_to_sqlite(cursor, conn, ddb, table):
    print(f"← PULL Dynamo → SQLite: {table}")

    # 1. Check if Dynamo table exists
    try:
        ddb.Table(table).load()
    except:
        print(f"⚠ DynamoDB table '{table}' NOT FOUND — skipping pull.\n")
        return

    # 2. Scan DynamoDB table
    items = ddb.Table(table).scan().get("Items", [])

    # 3. Check SQLite table exists
    try:
        cursor.execute(f"PRAGMA table_info({table})")
        columns = {col[1] for col in cursor.fetchall()}
    except:
        print(f"⚠ SQLite table '{table}' does NOT exist — skipping pull.\n")
        return

    # 4. Insert or update
    for item in items:
        item_sql = dynamo_item_to_sql_dict(item)

        if "id" not in item_sql:
            continue

        row_id = item_sql["id"]

        cursor.execute(f"SELECT id FROM {table} WHERE id = ?", (row_id,))
        exists = cursor.fetchone()

        if exists:
            # Update existing row
            fields = ", ".join([f"{k}=?" for k in item_sql.keys()])
            sql = f"UPDATE {table} SET {fields} WHERE id=?"
            vals = list(item_sql.values()) + [row_id]
            cursor.execute(sql, vals)
        else:
            # Insert new row
            cols = ",".join(item_sql.keys())
            qs = ",".join("?" for _ in item_sql)
            sql = f"INSERT INTO {table} ({cols}) VALUES ({qs})"
            cursor.execute(sql, list(item_sql.values()))

    conn.commit()
    print(f"✔ Dynamo → SQLite synced ({len(items)} rows)\n")

# -------------------------------
# SQLITE → DYNAMO SYNC (PUSH)
# -------------------------------

def push_sqlite_to_dynamo(cursor, ddb, table):
    print(f"→ PUSH SQLite → Dynamo: {table}")

    # 1. SQLite table must exist
    try:
        cursor.execute(f"SELECT * FROM {table}")
    except:
        print(f"⚠ SQLite table '{table}' not found — skipping push.\n")
        return

    rows = cursor.fetchall()
    table_ddb = ddb.Table(table)

    # 2. Dynamo table must exist
    try:
        table_ddb.load()
    except:
        print(f"❌ Dynamo table '{table}' does not exist! Create it first.\n")
        return

    # 3. Batch write to Dynamo
    with table_ddb.batch_writer(overwrite_by_pkeys=['id']) as batch:
        for row in rows:
            item = sqlite_row_to_dict(cursor, row)
            if "id" in item:
                item["id"] = str(item["id"])  # important: Dynamo uses string keys

            # Convert data for Dynamo
            for k, v in item.items():
                item[k] = to_dynamo(v)

            batch.put_item(Item=item)

    print(f"✔ SQLite → Dynamo synced ({len(rows)} rows)\n")

# -------------------------------
# MAIN TWO-WAY SYNC FUNCTION
# -------------------------------

def two_way_sync():
    print("\n===============================")
    print(" 🔄 TWO-WAY SYNC STARTED")
    print("===============================\n")

    conn = sqlite3.connect(SQLITE_PATH)
    cursor = conn.cursor()

    ddb = boto3.resource("dynamodb", region_name=REGION)

    for table in TABLES:
        print(f"=== TABLE: {table} ===")

        # ORDER MATTERS:
        # 1. Pull Dynamo → SQLite
        pull_from_dynamo_to_sqlite(cursor, conn, ddb, table)

        # 2. Push SQLite → Dynamo
        push_sqlite_to_dynamo(cursor, ddb, table)

    conn.close()

    print("\n===============================")
    print(" 🎉 TWO-WAY SYNC COMPLETE")
    print("===============================\n")


if __name__ == "__main__":
    two_way_sync()
