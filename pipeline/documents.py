"""Where saved agenda and minutes PDFs are kept.

By default they are committed with the rest of the data, under
data/meetings/agendas/ and data/meetings/minutes/, and copied into the built
site. That doesn't last: the PDFs average well over a megabyte, git keeps every
one forever, and a GitHub Pages site may be at most 1 GB. A town with a
[storage] table keeps them in an S3-compatible bucket (Cloudflare R2) instead,
served from the bucket's public address. Git then keeps only what is read from
each PDF (its text, summary and SHA-256 hash).

  [storage]
  endpoint = "https://<account id>.r2.cloudflarestorage.com"
  bucket = "publick-documents"
  public_url = "https://files.publick.org"
  prefix = "gloucester"   # optional; defaults to the town's config name

The keys come from the STORAGE_ACCESS_KEY_ID and STORAGE_SECRET_ACCESS_KEY
environment variables. Building the site needs no keys, only public_url.

A bucket on Amazon S3 is named by its region instead of an endpoint:

  [storage]
  region = "us-east-2"
  bucket = "<bucket name>"
  public_url = "https://files.example.org"

It takes the same keys (with STORAGE_SESSION_TOKEN, for a role's), or, with
STORAGE_CREDENTIALS=default, the job's own AWS credentials (boto3's: AWS_*
variables, a web identity token, a container's or instance's role), which are
then used even where the keys are set too. An endpoint's store always takes
its keys, whatever STORAGE_CREDENTIALS says, so a job can be given both while
its towns move from one bucket to the other. Layers merge key by key: a town that
moves to S3 alone, under a network whose [storage] names an endpoint, sets
endpoint = "" in its own table.

Setting DOCUMENTS_LOCAL=1 keeps PDFs under data/meetings even for a town with
a bucket: the tests do this, and so can a local run without keys. A dry run
(pipeline.update --dry-run) reads the bucket from its public address and keeps
what it would save there under data/meetings, in its copy of the data.

A PDF still in data/meetings (saved before the town had a bucket) is read and
linked from there, so a site builds correctly before, during and after the
move. To move a town's saved PDFs into its bucket:

    python -m pipeline.documents upload [--town gloucester]

It uploads each one, checks the bucket copy, and deletes the local file; the
daily workflow runs it and commits the deletions.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from pipeline.config import DATA_DIR, DEFAULT_TOWN, load_config
from pipeline.files import write_atomic
from pipeline.http import FetchError, dry_run

FOLDERS = ("agendas", "minutes")
# What each kind of file is served as: the documents are PDFs; a meeting's recording is kept as its audio
# and its transcript (pipeline/recordings.py).
CONTENT_TYPES = {".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8", ".ogg": "audio/ogg",
                 ".json": "application/json", ".gz": "application/gzip"}
# A saved file never changes: a changed agenda is a new document with a new id.
CACHE_CONTROL = "public, max-age=31536000, immutable"


class LocalDocuments:
    """PDFs committed under data/meetings/<folder>/ and copied into the site."""

    def __init__(self, data_dir: Path):
        self.root = data_dir / "meetings"

    def local_path(self, folder: str, name: str) -> Path:
        return self.root / folder / name

    def put(self, folder: str, name: str, content: bytes, cache_control: str = CACHE_CONTROL) -> None:
        path = self.local_path(folder, name)
        write_atomic(path, content)

    def get(self, folder: str, name: str) -> bytes:
        return self.local_path(folder, name).read_bytes()

    def url(self, folder: str, name: str) -> str:
        return f"/meetings/{folder}/{name}"


class BucketDocuments(LocalDocuments):
    """PDFs in an S3-compatible bucket, under <prefix>/<folder>/<name>."""

    def __init__(self, settings: dict, prefix: str, data_dir: Path):
        super().__init__(data_dir)
        self.settings = settings
        self.bucket = settings["bucket"]
        self.prefix = settings.get("prefix", prefix).strip("/")
        self.public_url = settings["public_url"].rstrip("/")
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = make_client(self.settings)
        return self._client

    def key(self, folder: str, name: str) -> str:
        return f"{self.prefix}/{folder}/{name}"

    def put(self, folder: str, name: str, content: bytes, cache_control: str = CACHE_CONTROL) -> None:
        """Save a file. A document never changes (CACHE_CONTROL); a file that does (an index of others) gives
        its own cache_control."""
        try:
            self.client.put_object(Bucket=self.bucket, Key=self.key(folder, name), Body=content,
                                   ContentType=content_type(name), CacheControl=cache_control)
        except Exception as e:  # botocore errors; the caller moves on to the next document
            raise FetchError(f"storage: could not save {folder}/{name}: {e}") from e

    def get(self, folder: str, name: str) -> bytes:
        local = self.local_path(folder, name)
        if local.exists():
            return local.read_bytes()
        try:
            return self.client.get_object(Bucket=self.bucket, Key=self.key(folder, name))["Body"].read()
        except Exception as e:
            raise FetchError(f"storage: could not read {folder}/{name}: {e}") from e

    def url(self, folder: str, name: str) -> str:
        if self.local_path(folder, name).exists():
            return super().url(folder, name)
        return f"{self.public_url}/{self.key(folder, name)}"

    def stored_size(self, folder: str, name: str) -> int | None:
        """The file's size in the bucket; None where it isn't there, or its size can't be had: upload() then saves it
        again, and checks it arrived. The bucket's answer, where it isn't that the file isn't there, is warned of;
        a client that can't be made (FetchError) fails the save after, which reports it."""
        from botocore.exceptions import BotoCoreError, ClientError
        try:
            return self.client.head_object(Bucket=self.bucket, Key=self.key(folder, name))["ContentLength"]
        except ClientError as e:
            code = str(e.response.get("Error", {}).get("Code", ""))
            if code not in NOT_THERE:
                print(f"::warning::storage: {folder}/{name}'s size couldn't be had (ClientError {code})")
            return None
        except BotoCoreError as e:
            print(f"::warning::storage: {folder}/{name}'s size couldn't be had ({type(e).__name__})")
            return None
        except FetchError:
            return None


# The codes of a bucket's answer to a HEAD request for a file that isn't there.
NOT_THERE = ("404", "NoSuchKey", "NotFound")


class DryRunDocuments(BucketDocuments):
    """A dry run's view of the town's bucket: read from its public address, with what would be saved there
    kept under data/meetings instead (a copy, which the dry run throws away). It never reaches the bucket's
    own API, with or without keys."""

    @property
    def client(self):
        raise FetchError("storage: a dry run doesn't use the bucket's keys")

    def put(self, folder: str, name: str, content: bytes, cache_control: str = CACHE_CONTROL) -> None:
        LocalDocuments.put(self, folder, name, content)

    def get(self, folder: str, name: str) -> bytes:
        local = self.local_path(folder, name)
        if local.exists():
            return local.read_bytes()
        import requests

        try:
            response = requests.get(self.url(folder, name), timeout=60)
        except requests.RequestException as e:
            raise FetchError(f"storage: could not read {folder}/{name}: {e}") from e
        if response.status_code != 200:
            raise FetchError(f"storage: could not read {folder}/{name}: HTTP {response.status_code}",
                             response.status_code)
        return response.content

    def stored_size(self, folder: str, name: str) -> int | None:
        return None


def content_type(name: str) -> str:
    return CONTENT_TYPES.get(Path(name).suffix.lower(), "application/octet-stream")


def credentials(settings: dict) -> str | None:
    """How the bucket's client signs in: "keys" (STORAGE_ACCESS_KEY_ID and STORAGE_SECRET_ACCESS_KEY), "default"
    (the job's own AWS credentials, for a bucket on Amazon S3 with STORAGE_CREDENTIALS=default), or None when it
    can't: then only the bucket's public address can be read."""
    chosen = os.environ.get("STORAGE_CREDENTIALS") or None
    if chosen not in (None, "default"):
        raise FetchError(f"storage: STORAGE_CREDENTIALS is {chosen!r}: it may only be \"default\"")
    if chosen and not settings.get("endpoint"):
        return "default"
    if os.environ.get("STORAGE_ACCESS_KEY_ID") and os.environ.get("STORAGE_SECRET_ACCESS_KEY"):
        return "keys"
    return None


def make_client(settings: dict):
    """The bucket's client: an S3-compatible store's at its endpoint, with its keys, in the region "auto"; or
    Amazon S3's in [storage] region, with the keys or the job's own
    credentials (credentials())."""
    if dry_run():
        raise FetchError("storage: a dry run doesn't use the bucket's keys")
    endpoint, region = settings.get("endpoint") or None, settings.get("region") or None
    if not endpoint and (not region or region == "auto"):
        raise FetchError("storage: [storage] needs an endpoint for an S3-compatible store, or the bucket's region "
                         "for Amazon S3")
    how = credentials(settings)
    if how is None:
        raise FetchError("storage: STORAGE_ACCESS_KEY_ID and STORAGE_SECRET_ACCESS_KEY must be set"
                         + ("" if endpoint else ", or STORAGE_CREDENTIALS=default"))
    import boto3

    options = {}
    if how == "keys":
        options = {"aws_access_key_id": os.environ["STORAGE_ACCESS_KEY_ID"],
                   "aws_secret_access_key": os.environ["STORAGE_SECRET_ACCESS_KEY"]}
        if os.environ.get("STORAGE_SESSION_TOKEN"):
            # A role's keys for this job, as GitHub's OIDC gives them.
            options["aws_session_token"] = os.environ["STORAGE_SESSION_TOKEN"]
    # An endpoint's store is signed for "auto" (R2's), whatever region a layer below set for Amazon's.
    return boto3.client("s3", endpoint_url=endpoint, region_name="auto" if endpoint else region, **options)


def open_documents(config: dict, data_dir: Path) -> LocalDocuments:
    """The town's document store: its bucket if it has a [storage] table, else data/meetings."""
    if "storage" in config and not os.environ.get("DOCUMENTS_LOCAL"):
        kind = DryRunDocuments if dry_run() else BucketDocuments
        return kind(config["storage"], config["slug"], data_dir)
    return LocalDocuments(data_dir)


def upload(store: BucketDocuments) -> dict:
    """Move every PDF still under data/meetings into the bucket. A local file is
    deleted only once the bucket holds a copy of the same size."""
    moved, errors = 0, []
    for folder in FOLDERS:
        directory = store.root / folder
        for path in sorted(directory.glob("*.pdf")) if directory.exists() else []:
            content = path.read_bytes()
            try:
                if store.stored_size(folder, path.name) != len(content):
                    store.put(folder, path.name, content)
                if store.stored_size(folder, path.name) != len(content):
                    raise FetchError(f"storage: {folder}/{path.name} did not arrive intact")
            except FetchError as e:
                errors.append(str(e))
                continue
            path.unlink()
            moved += 1
        if directory.exists() and not any(directory.iterdir()):
            directory.rmdir()
    return {"moved": moved, "errors": errors}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["upload"])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    config = load_config(args.town)
    store = open_documents(config, args.data)
    if not isinstance(store, BucketDocuments):
        print(f"::notice::No [storage] in config/{args.town}.toml; PDFs stay in data/meetings.")
        return 0
    try:
        result = upload(store)
    except FetchError as e:
        print(f"::error::{e}")
        return 1
    print(json.dumps(result, indent=2))
    for error in result["errors"]:
        print(f"::warning::{error}")
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
