"""Private issue evidence storage. Storage keys stay on the server."""

import io
import os
import re
import uuid
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError
from flask import send_file


MAX_PHOTO_BYTES = 4 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_000_000
KEY_PATTERN = re.compile(r"[0-9a-f]{32}\.jpg")


class InvalidEvidence(ValueError):
    pass


def encode_photo(upload):
    raw = upload.stream.read(MAX_PHOTO_BYTES + 1)
    if not raw or len(raw) > MAX_PHOTO_BYTES:
        raise InvalidEvidence("Choose a non-empty image up to 4 MB.")
    try:
        with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as source:
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise InvalidEvidence("The image exceeds 16 megapixels.")
            source.verify()
        with Image.open(io.BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((1920, 1920))
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=86)
            return output.getvalue()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise InvalidEvidence("Choose a valid JPEG, PNG, or WebP image.") from error


def _object_storage():
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=os.getenv("S3_ENDPOINT_URL") or None,
        region_name=os.getenv("S3_REGION", "auto"),
        aws_access_key_id=os.getenv("S3_ACCESS_KEY_ID") or None,
        aws_secret_access_key=os.getenv("S3_SECRET_ACCESS_KEY") or None,
    )


def _local_root():
    demo = os.getenv("TERRASYNC_DEMO", "false").lower() == "true"
    default = Path(__file__).resolve().parent / "instance" / ("demo-evidence" if demo else "evidence")
    setting = "DEMO_EVIDENCE_DIR" if demo else "EVIDENCE_DIR"
    return Path(os.getenv(setting) or default)


def store_photo(data):
    key = f"{uuid.uuid4().hex}.jpg"
    bucket = os.getenv("S3_BUCKET")
    if bucket:
        _object_storage().put_object(Bucket=bucket, Key=f"issues/{key}", Body=data, ContentType="image/jpeg")
    else:
        if os.getenv("VERCEL"):
            raise RuntimeError("Private object storage is required on Vercel.")
        root = _local_root()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (root / key).open("xb") as target:
            target.write(data)
    return key


def discard_photo(key):
    bucket = os.getenv("S3_BUCKET")
    if bucket:
        _object_storage().delete_object(Bucket=bucket, Key=f"issues/{key}")
    else:
        (_local_root() / key).unlink(missing_ok=True)


def send_photo(key, legacy_directory):
    if KEY_PATTERN.fullmatch(key):
        bucket = os.getenv("S3_BUCKET")
        if bucket:
            from botocore.exceptions import ClientError

            try:
                result = _object_storage().get_object(Bucket=bucket, Key=f"issues/{key}")
            except ClientError as error:
                if error.response["Error"]["Code"] in {"NoSuchKey", "404"}:
                    raise FileNotFoundError(key) from error
                raise
            with result["Body"] as body:
                return send_file(io.BytesIO(body.read()), mimetype="image/jpeg")
        return send_file(_local_root() / key, mimetype="image/jpeg")
    if re.fullmatch(r"/uploads/issues/[0-9a-f]{32}\.(jpg|jpeg|png|webp)", key):
        return send_file(legacy_directory / Path(key).name)
    raise FileNotFoundError(key)
