import boto3

# Set your region
REGION = "us-east-1"

dynamo = boto3.client("dynamodb", region_name=REGION)

tables = [
    "users",
    "groups",
    "group_memberships",
    "files",
    "messages",
    "file_activity_logs"
]

for name in tables:
    print(f"Creating table: {name} ...")

    try:
        dynamo.create_table(
            TableName=name,
            AttributeDefinitions=[
                {"AttributeName": "id", "AttributeType": "S"}
            ],
            KeySchema=[
                {"AttributeName": "id", "KeyType": "HASH"}
            ],
            BillingMode="PAY_PER_REQUEST"
        )
        print(f"✔ Created table: {name}")

    except dynamo.exceptions.ResourceInUseException:
        print(f"⚠ Table '{name}' already exists — skipping...")

    except Exception as e:
        print(f"❌ Error creating table {name}: {e}")

print("Done!")
