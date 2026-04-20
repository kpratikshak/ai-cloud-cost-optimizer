import boto3
import datetime
import os
import json

# =====================================================
# AWS Central Clients (use Lambda's own execution role)
# =====================================================
sns      = boto3.client('sns')
s3       = boto3.client('s3')
dynamodb = boto3.resource('dynamodb')
sts      = boto3.client('sts')

# =====================================================
# Configuration — set these as Lambda Environment Vars
# =====================================================
API_BASE_URL    = os.environ.get("API_BASE_URL", "your-api-gateway-url")
SNS_TOPIC       = os.environ.get("SNS_TOPIC",    "your-sns-topic-arn")
BUCKET_NAME     = os.environ.get("BUCKET_NAME",  "your-s3-bucket-name")

# ── Multi-Account: comma-separated Role ARNs in env var, or hard-code below ──
_arns_env = os.environ.get("TARGET_ACCOUNT_ARNS", "")
TARGET_ACCOUNTS: list[str] = (
    [a.strip() for a in _arns_env.split(",") if a.strip()]
    if _arns_env
    else [
        "arn:aws:iam::123456789012:role/FinOpsCrossAccountRole",
        "arn:aws:iam::987654321098:role/FinOpsCrossAccountRole",
    ]
)

# ── DynamoDB tables ──
history_table = dynamodb.Table("ai-cost-history")
users_table   = dynamodb.Table("ai-rbac-users")   # schema: {token (PK), role, username}

# =====================================================
# RBAC helpers
# =====================================================

ROLES = {
    "admin":  {"can_stop", "can_start", "can_terminate", "can_delete_volume", "can_release_eip"},
    "viewer": set(),   # read-only: may view reports but cannot execute actions
}

ACTION_PERMISSIONS = {
    "stop_ec2":      "can_stop",
    "start_ec2":     "can_start",
    "terminate_ec2": "can_terminate",
    "delete_volume": "can_delete_volume",
    "release_eip":   "can_release_eip",
}


def get_user_by_token(token: str) -> dict | None:
    """
    Look up a user record from DynamoDB by their bearer token.
    Returns the item dict (with 'role' and 'username') or None if not found.
    """
    try:
        resp = users_table.get_item(Key={"token": token})
        return resp.get("Item")
    except Exception:
        return None


def user_can(user: dict, action: str) -> bool:
    """Return True if the user's role grants the required permission for *action*."""
    role        = user.get("role", "viewer")
    required    = ACTION_PERMISSIONS.get(action, "")
    permissions = ROLES.get(role, set())
    return required in permissions


def _auth_form(action: str, resource: str, error: str = "") -> dict:
    """Render the token-based login form."""
    error_html = f'<p style="color:red">{error}</p>' if error else ""
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "text/html"},
        "body": f"""
        <html>
        <body style="font-family:Arial;text-align:center;margin-top:100px;">
            <h2>🔐 Approval Required</h2>
            {error_html}
            <form method="GET">
                <input type="hidden" name="action"   value="{action}">
                <input type="hidden" name="resource" value="{resource}">
                <label>Bearer Token</label><br>
                <input type="password" name="token" placeholder="Paste your access token" style="width:320px"/><br><br>
                <button type="submit">Authenticate &amp; Approve</button>
            </form>
            <p style="color:#888;font-size:0.85em">
                Tokens are managed in DynamoDB <code>ai-rbac-users</code>.<br>
                Viewers may only see reports; Admins may execute lifecycle actions.
            </p>
        </body>
        </html>
        """,
    }

# =====================================================
# Multi-Account helpers
# =====================================================

def get_cross_account_client(service: str, role_arn: str):
    """
    Assume *role_arn* via STS and return a boto3 client for *service*
    scoped to the temporary credentials.
    """
    assumed = sts.assume_role(
        RoleArn=role_arn,
        RoleSessionName="FinOpsAnalysisSession"
    )
    creds = assumed["Credentials"]
    return boto3.client(
        service,
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
    )

# =====================================================
# ENTRY POINT
# =====================================================

def lambda_handler(event, context):
    if event.get("queryStringParameters") is not None:
        return approval_mode(event)
    return analysis_mode()

# =====================================================
# APPROVAL MODE  (human-in-the-loop via API Gateway)
# =====================================================

def approval_mode(event):
    params   = event.get("queryStringParameters") or {}
    action   = params.get("action",   "")
    resource = params.get("resource", "")
    token    = params.get("token",    "")

    # ── Step 1: show login form if no token supplied ──
    if not token:
        return _auth_form(action, resource)

    # ── Step 2: validate token against DynamoDB ──
    user = get_user_by_token(token)
    if not user:
        return _auth_form(action, resource, error="❌ Invalid or expired token.")

    # ── Step 3: RBAC permission check ──
    if not user_can(user, action):
        role = user.get("role", "viewer")
        return {
            "statusCode": 403,
            "headers": {"Content-Type": "text/html"},
            "body": (
                f"<h2>⛔ Access Denied</h2>"
                f"<p>Your role (<strong>{role}</strong>) does not permit "
                f"<code>{action}</code>.</p>"
                f"<p>Contact an Administrator to request elevated access.</p>"
            ),
        }

    # ── Step 4: execute the approved action ──
    try:
        # Determine which account this resource lives in.
        # The approval link embeds an optional "account_role" param so we can
        # assume the right cross-account role.  Falls back to local credentials.
        account_role = params.get("account_role", "")
        if account_role:
            ec2 = get_cross_account_client("ec2", account_role)
        else:
            ec2 = boto3.client("ec2")

        if action == "stop_ec2":
            ec2.stop_instances(InstanceIds=[resource])
        elif action == "start_ec2":
            ec2.start_instances(InstanceIds=[resource])
        elif action == "terminate_ec2":
            ec2.terminate_instances(InstanceIds=[resource])
        elif action == "delete_volume":
            ec2.delete_volume(VolumeId=resource)
        elif action == "release_eip":
            ec2.release_address(AllocationId=resource)
        else:
            return {"statusCode": 400, "body": f"Unknown action: {action}"}

        username = user.get("username", "unknown")
        return {
            "statusCode": 200,
            "headers": {"Content-Type": "text/html"},
            "body": (
                f"<h2>✅ Action executed successfully</h2>"
                f"<p>Action: <code>{action}</code> on <code>{resource}</code></p>"
                f"<p>Performed by: <strong>{username}</strong> "
                f"(role: {user.get('role', 'viewer')})</p>"
            ),
        }

    except Exception as exc:
        return {"statusCode": 500, "body": str(exc)}

# =====================================================
# AI HELPERS
# =====================================================

def predict_idle(cpu_history: list[float]) -> bool:
    if not cpu_history:
        return False
    return (sum(cpu_history) / len(cpu_history)) < 10


def get_last_week() -> dict | None:
    last_week = (datetime.datetime.utcnow() - datetime.timedelta(days=7)).strftime("%Y-%m-%d")
    resp = history_table.get_item(Key={"report_date": last_week})
    return resp.get("Item")

# =====================================================
# ANALYSIS MODE  (multi-account scan)
# =====================================================

def _scan_account(role_arn: str, now: datetime.datetime) -> tuple[str, int, int, int]:
    """
    Scan a single AWS account (identified by *role_arn*) and return
    (report_fragment, idle_count, ebs_count, eip_count).
    """
    account_id  = role_arn.split(":")[4]
    ec2_client  = get_cross_account_client("ec2",         role_arn)
    cw_client   = get_cross_account_client("cloudwatch",  role_arn)

    idle_count = 0
    ebs_count  = 0
    eip_count  = 0
    fragment   = f"\n{'='*50}\n📦 Account: {account_id}\n{'='*50}\n"

    # ── EC2 instances ──
    instances = ec2_client.describe_instances()
    for r in instances["Reservations"]:
        for i in r["Instances"]:
            instance_id = i["InstanceId"]
            state       = i["State"]["Name"]

            metrics = cw_client.get_metric_statistics(
                Namespace="AWS/EC2",
                MetricName="CPUUtilization",
                Dimensions=[{"Name": "InstanceId", "Value": instance_id}],
                StartTime=now - datetime.timedelta(days=3),
                EndTime=now,
                Period=86400,
                Statistics=["Average"],
            )
            cpu_history = [dp["Average"] for dp in metrics["Datapoints"]]
            is_idle     = predict_idle(cpu_history)

            # Build approval links that carry the cross-account role so the
            # Lambda can re-assume it when the human clicks Approve.
            def link(action):
                return (
                    f"{API_BASE_URL}/approve"
                    f"?action={action}&resource={instance_id}"
                    f"&account_role={role_arn}"
                )

            if state == "running" and is_idle:
                idle_count += 1
                fragment += (
                    f"\n⚠️  Idle Running EC2: {instance_id}\n"
                    f"   Stop:  {link('stop_ec2')}\n"
                )
            elif state == "stopped":
                fragment += (
                    f"\n🛑 Stopped EC2: {instance_id}\n"
                    f"   Start:     {link('start_ec2')}\n"
                    f"   Terminate: {link('terminate_ec2')}\n"
                )

    # ── Unattached EBS ──
    volumes = ec2_client.describe_volumes()
    for v in volumes["Volumes"]:
        if not v["Attachments"]:
            ebs_count += 1
            vol_id = v["VolumeId"]
            delete_link = (
                f"{API_BASE_URL}/approve"
                f"?action=delete_volume&resource={vol_id}"
                f"&account_role={role_arn}"
            )
            fragment += f"\n💾 Unattached EBS: {vol_id}\n   Delete: {delete_link}\n"

    # ── Unused Elastic IPs ──
    addresses = ec2_client.describe_addresses()
    for a in addresses["Addresses"]:
        if "InstanceId" not in a:
            eip_count += 1
            alloc_id = a["AllocationId"]
            release_link = (
                f"{API_BASE_URL}/approve"
                f"?action=release_eip&resource={alloc_id}"
                f"&account_role={role_arn}"
            )
            fragment += f"\n🌐 Unused Elastic IP: {alloc_id}\n   Release: {release_link}\n"

    fragment += (
        f"\nAccount {account_id} summary: "
        f"{idle_count} idle EC2, {ebs_count} unattached EBS, {eip_count} unused EIP\n"
    )
    return fragment, idle_count, ebs_count, eip_count


def analysis_mode() -> dict:
    now = datetime.datetime.utcnow()

    total_idle = 0
    total_ebs  = 0
    total_eip  = 0
    report     = "🚀 Autonomous FinOps AI — Multi-Account Weekly Report\n\n"
    report    += f"Generated: {now.strftime('%Y-%m-%d %H:%M UTC')}\n"
    report    += f"Accounts monitored: {len(TARGET_ACCOUNTS)}\n"

    # ── Scan every configured account ──
    for role_arn in TARGET_ACCOUNTS:
        try:
            fragment, idle, ebs, eip = _scan_account(role_arn, now)
            report     += fragment
            total_idle += idle
            total_ebs  += ebs
            total_eip  += eip
        except Exception as exc:
            account_id = role_arn.split(":")[4]
            report += f"\n⚠️  Could not scan account {account_id}: {exc}\n"

    # ── Organisation-wide summary ──
    report += (
        f"\n{'='*50}\n"
        f"📊 Organisation Total\n"
        f"{'='*50}\n"
        f"  Idle EC2 instances : {total_idle}\n"
        f"  Unattached EBS     : {total_ebs}\n"
        f"  Unused Elastic IPs : {total_eip}\n"
    )

    # ── DynamoDB: persist today's counts ──
    today = now.strftime("%Y-%m-%d")
    history_table.put_item(
        Item={
            "report_date":    today,
            "idle_ec2":       total_idle,
            "unattached_ebs": total_ebs,
            "unused_eip":     total_eip,
        }
    )

    # ── AI Insight: compare with last week ──
    previous = get_last_week()
    if previous:
        diff = previous["idle_ec2"] - total_idle
        if diff > 0:
            report += f"\n🤖 AI Insight: Idle EC2 reduced by {diff} vs last week ✅\n"
        elif diff < 0:
            report += f"\n🤖 AI Insight: Idle EC2 increased by {abs(diff)} vs last week ⚠️\n"
        else:
            report += "\n🤖 AI Insight: Idle EC2 count unchanged vs last week.\n"

    # ── S3: store report ──
    key = f"ai-reports/report-{today}.txt"
    s3.put_object(Bucket=BUCKET_NAME, Key=key, Body=report)
    report += f"\n📁 Report stored: s3://{BUCKET_NAME}/{key}\n"

    # ── SNS: email notification ──
    sns.publish(
        TopicArn=SNS_TOPIC,
        Message=report,
        Subject="🚀 Autonomous FinOps AI — Multi-Account Weekly Report",
    )

    return {"status": "analysis completed", "accounts_scanned": len(TARGET_ACCOUNTS)}