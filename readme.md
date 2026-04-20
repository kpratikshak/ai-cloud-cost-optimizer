# 🚀 Autonomous AI Cloud Optimization System

A **serverless cloud governance and cost optimization platform** built on AWS that automatically detects inefficient resources across **multiple AWS accounts**, generates insights, and enables secure **role-based human-approved** lifecycle automation.

---

## 📌 Project Overview

Cloud infrastructure waste is a common challenge in modern organizations. Idle resources such as unused EC2 instances, unattached EBS volumes, and orphan Elastic IPs silently increase operational costs.

This project introduces an **AI-assisted cloud optimization system** that continuously monitors infrastructure usage across your entire AWS Organization, identifies inefficiencies, and suggests lifecycle actions such as **Start, Stop, or Terminate** — gated by **role-based access control (RBAC)**.

---

## 🧠 Key Features

### 🔍 Intelligent Resource Detection
- Detects idle EC2 instances using **CloudWatch CPU metrics**
- Identifies **unattached EBS volumes**
- Detects **unused Elastic IPs**

### 🌐 Multi-Account Monitoring *(New)*
- Iterates over any number of AWS accounts via **STS `AssumeRole`**
- Each account is scanned with temporary, least-privilege credentials
- Organisation-wide totals + per-account breakdown in every report

### 🔐 Role-Based Access Control (RBAC) *(New)*
- Token-based authentication replaces single shared password
- Two built-in roles: **Admin** (full lifecycle control) and **Viewer** (read-only)
- Tokens stored in DynamoDB `ai-rbac-users`; rotate without code changes
- Every approval link records which account role to re-assume, so destructive actions are always scoped correctly

### ⚙️ Smart Lifecycle Automation
- Running & idle instances → Suggest **Stop**
- Stopped instances → Suggest **Start or Terminate**
- Unattached EBS → Suggest **Delete**
- Unused Elastic IPs → Suggest **Release**

### 📧 Automated Notifications
- Sends multi-account optimization alerts via **Amazon SNS**
- Approval links embed the target account role ARN

### 📊 Weekly AI Insights
- Stores organisation-wide historical data in **DynamoDB**
- Compares weekly idle-EC2 trend

### 📁 Cloud Reporting
- Optimization reports stored in **Amazon S3**

---

## 🏗 Architecture Overview

```
CloudWatch Metrics (per account)
        │
        ▼
   AWS Lambda  ◄──── STS AssumeRole ────► Account A / B / C …
 (AI Analysis Engine)
        │
        ├──────────► DynamoDB  (history + RBAC users)
        │
        ├──────────► S3        (weekly reports)
        │
        ▼
    Amazon SNS  (email with approval links)
        │
        ▼
   API Gateway  (token auth + RBAC check)
        │
        ▼
  Resource Lifecycle  —  Stop / Start / Terminate / Delete / Release
```

---

## 🛠 AWS Services Used

| Service               | Purpose                                                          |
|-----------------------|------------------------------------------------------------------|
| **AWS Lambda**        | Core automation engine; multi-account scan + RBAC enforcement    |
| **AWS STS**           | Assumes cross-account roles for temporary scoped credentials     |
| **Amazon EC2**        | Compute resources monitored and optimized                        |
| **Amazon CloudWatch** | CPU metrics for idle detection                                   |
| **Amazon API Gateway**| Secure approval endpoint with token-based RBAC                   |
| **Amazon SNS**        | Automated email alerts with approval links                       |
| **Amazon S3**         | Stores optimization reports                                      |
| **Amazon DynamoDB**   | Stores weekly history **and** RBAC user/token records            |
| **AWS IAM**           | Cross-account trust policies; least-privilege execution role     |

---

## ⚙️ Setup Guide

### 1. Environment Variables (Lambda)

| Variable              | Description                                                   |
|-----------------------|---------------------------------------------------------------|
| `API_BASE_URL`        | API Gateway invoke URL (e.g. `https://abc.execute-api…`)     |
| `SNS_TOPIC`           | SNS Topic ARN                                                 |
| `BUCKET_NAME`         | S3 bucket for reports                                         |
| `TARGET_ACCOUNT_ARNS` | Comma-separated list of cross-account Role ARNs to scan       |

### 2. Multi-Account IAM Setup

#### Step A — Create the cross-account role in every *target* account

Deploy an IAM Role named `FinOpsCrossAccountRole` with this **Trust Policy** (replace `CENTRAL_ACCOUNT_ID` and `LambdaExecutionRole`):

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {
      "AWS": "arn:aws:iam::CENTRAL_ACCOUNT_ID:role/LambdaExecutionRole"
    },
    "Action": "sts:AssumeRole"
  }]
}
```

Attach a **Permission Policy** granting read access to EC2 and CloudWatch:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": [
      "ec2:DescribeInstances",
      "ec2:DescribeVolumes",
      "ec2:DescribeAddresses",
      "ec2:StopInstances",
      "ec2:StartInstances",
      "ec2:TerminateInstances",
      "ec2:DeleteVolume",
      "ec2:ReleaseAddress",
      "cloudwatch:GetMetricStatistics"
    ],
    "Resource": "*"
  }]
}
```

#### Step B — Allow the *central* Lambda execution role to assume those roles

Add this inline policy to `LambdaExecutionRole` in the central account:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": "sts:AssumeRole",
    "Resource": [
      "arn:aws:iam::123456789012:role/FinOpsCrossAccountRole",
      "arn:aws:iam::987654321098:role/FinOpsCrossAccountRole"
    ]
  }]
}
```

### 3. RBAC Setup — DynamoDB `ai-rbac-users` Table

Create a DynamoDB table:
- **Table name**: `ai-rbac-users`
- **Partition key**: `token` (String)

Insert user records:

```json
// Admin user
{ "token": "super-secret-admin-token-xyz", "role": "admin", "username": "alice" }

// Viewer user
{ "token": "viewer-readonly-token-abc", "role": "viewer", "username": "bob" }
```

**Role permissions:**

| Role     | Stop | Start | Terminate | Delete EBS | Release EIP |
|----------|------|-------|-----------|------------|-------------|
| `admin`  | ✅   | ✅    | ✅        | ✅         | ✅          |
| `viewer` | ❌   | ❌    | ❌        | ❌         | ❌          |

> Tokens can be rotated at any time by updating DynamoDB — no Lambda redeployment needed.

---

## 📊 System Workflow

```
1️⃣  CloudWatch collects EC2 metrics per account
2️⃣  Lambda assumes each cross-account role via STS
3️⃣  Idle / orphan resources detected per account
4️⃣  Organisation-wide report generated
5️⃣  SNS email sent with per-account approval links
6️⃣  User opens approval link → token login form
7️⃣  Lambda validates token → checks RBAC role → executes action
8️⃣  Weekly data stored in DynamoDB (trend analysis)
9️⃣  Report archived in S3
```

---

## 📊 Optimization Logic

| Resource State      | Action             |
|---------------------|--------------------|
| Running + Idle      | Stop Instance      |
| Stopped             | Start or Terminate |
| Unattached EBS      | Delete Volume      |
| Unused Elastic IP   | Release Address    |

---

## 🎯 Project Goals

- Reduce cloud infrastructure waste across the entire AWS Organization
- Automate infrastructure governance with multi-account visibility
- Implement secure, token-based RBAC for all lifecycle actions
- Simulate real-world **FinOps cloud optimization systems**

---

## 💡 Real-World Applications

This system is suited for:

- **Cloud Engineering Teams**
- **DevOps Platforms**
- **FinOps Cost Optimization Teams**
- **Enterprise Infrastructure Governance Systems**

---

## 📈 Future Improvements

- Automated cost forecasting using AWS Cost Explorer
- Slack / Teams notifications
- Terraform module for one-click cross-account role deployment
- Web dashboard for report visualization

---

## ⭐ Contributions Are Welcome

Feel free to ⭐ the repository and share feedback!
