import os
import time

try:
    import boto3
    from botocore.config import Config
except ImportError:  # Allows local tests without boto3 installed
    boto3 = None
    Config = None

DEFAULT_BUCKET_NAME = "sm-iptv-playlists"
DIRS_TO_UPLOAD = ["playlists", "output"]
CONTENT_TYPES = {
    ".m3u": "application/vnd.apple.mpegurl",
    ".m3u8": "application/vnd.apple.mpegurl",
    ".json": "application/json",
    ".md": "text/markdown",
}
# Stale objects newer than this are kept to avoid racing with concurrent workflows
DEFAULT_PRUNE_MIN_AGE_SECONDS = 3600


def get_content_type(filename: str) -> str:
    """Returns the MIME type for a playlist/catalog file."""
    for ext, content_type in CONTENT_TYPES.items():
        if filename.endswith(ext):
            return content_type
    return "application/octet-stream"


def collect_local_files(dirs_to_upload=None):
    """Returns {r2_object_key: local_path} for every file under the given dirs."""
    local_files = {}
    for d in dirs_to_upload or DIRS_TO_UPLOAD:
        if not os.path.exists(d):
            continue
        for root, _dirs, files in os.walk(d):
            for file in files:
                local_path = os.path.join(root, file)
                object_name = os.path.relpath(local_path, ".").replace("\\", "/")
                local_files[object_name] = local_path
    return local_files


def list_remote_objects(s3, bucket_name: str, prefixes):
    """Lists all objects under the given key prefixes, paginating as needed."""
    objects = []
    for prefix in prefixes:
        kwargs = {"Bucket": bucket_name, "Prefix": prefix}
        while True:
            resp = s3.list_objects_v2(**kwargs)
            objects.extend(resp.get("Contents") or [])
            if not resp.get("IsTruncated"):
                break
            kwargs["ContinuationToken"] = resp["NextContinuationToken"]
    return objects


def is_older_than(last_modified, min_age_seconds: float, now_ts=None) -> bool:
    """Checks whether a remote object's LastModified is at least min_age_seconds old."""
    if min_age_seconds <= 0:
        return True
    if last_modified is None:
        return True
    if now_ts is None:
        now_ts = time.time()
    if isinstance(last_modified, (int, float)):
        modified_ts = float(last_modified)
    else:
        modified_ts = last_modified.timestamp()
    return (now_ts - modified_ts) >= min_age_seconds


def prune_stale_objects(
    s3,
    bucket_name: str,
    local_keys,
    prefixes=None,
    min_age_seconds: float = DEFAULT_PRUNE_MIN_AGE_SECONDS,
    now_ts=None,
):
    """Deletes remote objects under prefixes that no longer exist locally.

    Returns the list of deleted object keys. Objects modified within
    `min_age_seconds` are kept so concurrent workflow runs cannot delete
    files that were just uploaded by another run.
    """
    local_keys = set(local_keys)
    prefixes = prefixes or [d.rstrip("/") + "/" for d in DIRS_TO_UPLOAD]
    stale_keys = []
    for item in list_remote_objects(s3, bucket_name, prefixes):
        key = item.get("Key")
        if not key or key in local_keys:
            continue
        if not is_older_than(item.get("LastModified"), min_age_seconds, now_ts):
            continue
        stale_keys.append(key)

    if not stale_keys:
        return []

    for i in range(0, len(stale_keys), 1000):
        batch = stale_keys[i:i + 1000]
        s3.delete_objects(
            Bucket=bucket_name,
            Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True},
        )
    return stale_keys


def upload_to_r2(
    dirs_to_upload=None,
    min_age_seconds: float = DEFAULT_PRUNE_MIN_AGE_SECONDS,
):
    # R2 configuration from env
    account_id = os.environ.get("R2_ACCOUNT_ID")
    access_key = os.environ.get("R2_ACCESS_KEY_ID")
    secret_key = os.environ.get("R2_SECRET_ACCESS_KEY")
    bucket_name = os.environ.get("R2_BUCKET_NAME") or DEFAULT_BUCKET_NAME

    if not all([account_id, access_key, secret_key]):
        print("Missing R2 credentials. Skipping upload.")
        return
    if boto3 is None:
        print("Missing boto3 dependency. Skipping upload.")
        return

    s3 = boto3.client(
        "s3",
        endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(signature_version="s3v4"),
        region_name="auto",
    )

    dirs = dirs_to_upload or DIRS_TO_UPLOAD
    local_files = collect_local_files(dirs)

    for object_name, local_path in local_files.items():
        print(f"Uploading {local_path} as {object_name}...")
        s3.upload_file(
            local_path,
            bucket_name,
            object_name,
            ExtraArgs={"ContentType": get_content_type(object_name)},
        )

    deleted = prune_stale_objects(
        s3,
        bucket_name,
        local_files.keys(),
        prefixes=[d.rstrip("/") + "/" for d in dirs],
        min_age_seconds=min_age_seconds,
    )
    for key in deleted:
        print(f"Deleted stale remote object: {key}")

    print(
        f"R2 upload complete: {len(local_files)} uploaded, "
        f"{len(deleted)} stale deleted."
    )


if __name__ == "__main__":
    upload_to_r2()
