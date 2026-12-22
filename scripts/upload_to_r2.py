import os
import boto3
from botocore.config import Config

def upload_to_r2():
    # R2 configuration from env
    account_id = os.environ.get("R2_ACCOUNT_ID")
    access_key = os.environ.get("R2_ACCESS_KEY_ID")
    secret_key = os.environ.get("R2_SECRET_ACCESS_KEY")
    bucket_name = os.environ.get("R2_BUCKET_NAME", "sm-iptv-playlists")

    if not all([account_id, access_key, secret_key]):
        print("Missing R2 credentials. Skipping upload.")
        return

    s3 = boto3.client(
        "s3",
        endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(signature_version="s3v4"),
        region_name="auto",
    )

    # Directories to upload
    dirs_to_upload = ["playlists", "output"]

    for d in dirs_to_upload:
        if not os.path.exists(d):
            continue
        for root, dirs, files in os.walk(d):
            for file in files:
                local_path = os.path.join(root, file)
                # Cloudflare R2 structure (e.g. playlists/live_sports.m3u)
                object_name = local_path.replace("\\", "/")
                
                content_type = "application/octet-stream"
                if file.endswith(".m3u") or file.endswith(".m3u8"):
                    content_type = "application/vnd.apple.mpegurl"
                elif file.endswith(".json"):
                    content_type = "application/json"
                elif file.endswith(".md"):
                    content_type = "text/markdown"

                print(f"Uploading {local_path} as {object_name}...")
                s3.upload_file(local_path, bucket_name, object_name, ExtraArgs={'ContentType': content_type})

if __name__ == "__main__":
    upload_to_r2()
