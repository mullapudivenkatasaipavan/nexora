# sync_sqlite_to_dynamo.py
import sqlite3
import boto3
from decimal import Decimal
import json
from datetime import datetime

DB_PATH = "app.db"   # your sqlite database
REGION = "ap-southeast-2"

TABLES = {
    "users": "users",
    "groups": "groups",
    "group_memberships": "group_memberships",
    "files": "files",
    "messages": "messages",
    "file_activity_logs": "file_activity_logs"
}

def to_dynamo(v):
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    return v

def row_to_dict(cursor, row):
    return {cursor.description[i][0]: to_dynamo(row[i]) for i in range(len(row))}

def sync_table(cursor, ddb, sqlite_table, dynamo_table):
    print(f"Syncing table: {sqlite_table} → {dynamo_table}")

    cursor.execute(f"SELECT * FROM {sqlite_table}")
    rows = cursor.fetchall()
    total = len(rows)

    table = ddb.Table(dynamo_table)

    with table.batch_writer(overwrite_by_pkeys=['id']) as batch:
        for row in rows:
            item = row_to_dict(cursor, row)

            # Convert id to string (required by Dynamo)
            if "id" in item:
                item["id"] = str(item["id"])

            # Convert datetime to string if needed
            for k, v in item.items():
                if isinstance(v, datetime):
                    item[k] = v.isoformat()

            batch.put_item(Item=item)

    print(f"✔ Synced {total} rows\n")


def main():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    ddb = boto3.resource("dynamodb", region_name=REGION)

    for sqlite_table, dynamo_table in TABLES.items():
        try:
            sync_table(cursor, ddb, sqlite_table, dynamo_table)
        except Exception as e:
            print(f"❌ Error syncing {sqlite_table}: {e}")

    conn.close()
    print("🎉 Sync complete!")

if __name__ == "__main__":
    main()
