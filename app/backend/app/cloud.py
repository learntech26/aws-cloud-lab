"""AWS adapters, with local fallbacks when CLOUD_PROVIDER=local.

Credentials always come from the default boto3 chain. On EKS that's
EKS Pod Identity or IRSA, so no access keys in the image or in env vars.
"""
import json
import logging

from .config import env, settings
from .local_adapters import LocalStorage, Message, RedisQueue

log = logging.getLogger(__name__)
AWS = settings.provider == "aws"

if AWS:
    import boto3
    from botocore.config import Config

    _cfg = Config(retries={"max_attempts": 5, "mode": "standard"})
    _region = env("AWS_REGION", "ca-central-1")


# ---------- object storage: S3 ----------
class S3Storage:
    def __init__(self):
        self.bucket = env("DOCUMENTS_BUCKET")
        self.kms_key = env("DOCUMENTS_KMS_KEY_ID")
        self.s3 = boto3.client("s3", region_name=_region, config=_cfg)

    def put(self, key: str, data: bytes, content_type: str) -> None:
        extra = {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": self.kms_key} if self.kms_key else {}
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type, **extra)

    def get(self, key: str) -> bytes:
        return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def delete(self, key: str) -> None:
        self.s3.delete_object(Bucket=self.bucket, Key=key)


# ---------- queue: SQS (configure a redrive policy + DLQ in infra) ----------
class SQSQueue:
    def __init__(self):
        self.url = env("DOCUMENTS_QUEUE_URL")
        self.sqs = boto3.client("sqs", region_name=_region, config=_cfg)

    def send(self, body: dict) -> bool:
        self.sqs.send_message(QueueUrl=self.url, MessageBody=json.dumps(body))
        return True

    def receive(self, wait_seconds: int = 10) -> list[Message]:
        resp = self.sqs.receive_message(QueueUrl=self.url, MaxNumberOfMessages=5,
                                        WaitTimeSeconds=min(wait_seconds, 20))
        out = []
        for m in resp.get("Messages", []):
            handle = m["ReceiptHandle"]
            out.append(Message(
                body=json.loads(m["Body"]),
                ack=lambda h=handle: self.sqs.delete_message(QueueUrl=self.url, ReceiptHandle=h),
                # Leave it alone: it becomes visible again after the visibility timeout,
                # and moves to the DLQ after maxReceiveCount.
                nack=lambda: None,
            ))
        return out


# ---------- text extraction: Textract ----------
def extract_text(data: bytes, content_type: str) -> str:
    if content_type.startswith("text/"):
        return data.decode("utf-8", errors="replace")
    if AWS and content_type in ("image/png", "image/jpeg", "application/pdf"):
        textract = boto3.client("textract", region_name=env("TEXTRACT_REGION", _region), config=_cfg)
        # Synchronous API: single-page PDFs/images up to 10 MB. Multi-page PDFs need
        # start_document_text_detection (async, S3-based) - a good Step Functions exercise.
        resp = textract.detect_document_text(Document={"Bytes": data})
        return "\n".join(b["Text"] for b in resp.get("Blocks", []) if b.get("BlockType") == "LINE")
    return ""


# ---------- LLM: Bedrock ----------
def llm_json(system_prompt: str, user_text: str) -> str | None:
    """Returns the model's raw text (expected JSON), or None when no LLM is configured."""
    model_id = env("BEDROCK_MODEL_ID")
    if not (AWS and model_id):
        return None
    bedrock = boto3.client("bedrock-runtime", region_name=env("BEDROCK_REGION", _region), config=_cfg)
    kwargs = {}
    guardrail = env("BEDROCK_GUARDRAIL_ID")
    if guardrail:
        kwargs["guardrailConfig"] = {"guardrailIdentifier": guardrail,
                                     "guardrailVersion": env("BEDROCK_GUARDRAIL_VERSION", "DRAFT")}
    resp = bedrock.converse(
        modelId=model_id,
        system=[{"text": system_prompt}],
        messages=[{"role": "user", "content": [{"text": user_text}]}],
        inferenceConfig={"maxTokens": 2000, "temperature": 0},
        **kwargs,
    )
    return resp["output"]["message"]["content"][0]["text"]


# ---------- notifications: SNS (email/SMS subscriptions) ----------
def notify(owner_id: str, subject: str, message: str) -> None:
    topic = env("REMINDERS_TOPIC_ARN")
    if AWS and topic:
        sns = boto3.client("sns", region_name=_region, config=_cfg)
        sns.publish(TopicArn=topic, Subject=subject[:100], Message=message,
                    MessageAttributes={"owner_id": {"DataType": "String", "StringValue": owner_id}})
        return
    log.info("notification", extra={"owner_id": owner_id, "subject": subject, "body": message})


# ---------- activity log: DynamoDB (optional) ----------
def record_activity(owner_id: str, event: str, detail: dict) -> None:
    table = env("ACTIVITY_TABLE")
    if not (AWS and table):
        log.info("activity", extra={"owner_id": owner_id, "event": event, "detail": detail})
        return
    from datetime import datetime, timezone
    import uuid
    ddb = boto3.resource("dynamodb", region_name=_region, config=_cfg)
    now = datetime.now(timezone.utc).isoformat()
    ddb.Table(table).put_item(Item={
        "pk": f"USER#{owner_id}", "sk": f"TS#{now}#{uuid.uuid4().hex[:8]}",
        "event": event, "detail": json.dumps(detail, default=str), "ts": now,
    })


def storage():
    return S3Storage() if AWS else LocalStorage(settings.local_storage_dir)


def queue():
    return SQSQueue() if AWS else RedisQueue(settings.redis_url, settings.queue_name)
