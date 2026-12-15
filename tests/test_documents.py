"""Agenda and minutes PDFs kept in a bucket instead of git (pipeline/documents.py)."""

import copy
import io

import pytest
from botocore.exceptions import ClientError
from conftest import BUILT_AT, FETCHED_AT
from fakes import FakeAnthropic, FakeCityClient

from pipeline import bucket_data, build_site, documents, fetch_meetings, fetch_minutes, meeting_store, summarize
from pipeline.config import load_config
from pipeline.http import FetchError

PUBLIC_URL = "https://files.publick.example"


class FakeBucket:
    """The few S3 calls the store makes, kept in a dict."""

    def __init__(self, fail_puts: bool = False):
        self.objects = {}
        self.fail_puts = fail_puts

    def put_object(self, Bucket, Key, Body, ContentType, CacheControl):
        if self.fail_puts:
            raise RuntimeError("bucket unavailable")
        self.objects[Key] = {"body": bytes(Body), "type": ContentType, "cache": CacheControl}

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise RuntimeError("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[Key]["body"])}

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
        return {"ContentLength": len(self.objects[Key]["body"])}


def with_storage(config: dict) -> dict:
    town = copy.deepcopy(config)
    town["storage"] = {"endpoint": "https://account.r2.example", "bucket": "documents", "public_url": PUBLIC_URL + "/"}
    return town


@pytest.fixture(autouse=True)
def use_buckets(monkeypatch):
    monkeypatch.delenv("DOCUMENTS_LOCAL", raising=False)


@pytest.fixture
def bucket(monkeypatch):
    bucket = FakeBucket()
    monkeypatch.setattr(documents, "make_client", lambda settings: bucket)
    return bucket


def without_storage(config: dict) -> dict:
    town = copy.deepcopy(config)
    town.pop("storage", None)
    return town


def test_town_without_storage_keeps_pdfs_in_data(tmp_path):
    store = documents.open_documents(without_storage(load_config("gloucester")), tmp_path)
    assert type(store) is documents.LocalDocuments
    store.put("agendas", "1.pdf", b"%PDF-1")
    assert (tmp_path / "meetings" / "agendas" / "1.pdf").read_bytes() == b"%PDF-1"
    assert store.url("agendas", "1.pdf") == "/meetings/agendas/1.pdf"


def test_fetched_pdfs_go_to_the_bucket_not_git(tmp_path, bucket):
    config = with_storage(load_config("gloucester"))
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    fetch_minutes.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    assert not list((tmp_path / "meetings").rglob("*.pdf"))
    assert "gloucester/agendas/20124.pdf" in bucket.objects
    assert any(k.startswith("gloucester/minutes/") for k in bucket.objects)
    saved = bucket.objects["gloucester/agendas/20124.pdf"]
    assert saved["body"].startswith(b"%PDF") and saved["type"] == "application/pdf"
    assert "immutable" in saved["cache"]


def test_summaries_read_pdfs_from_the_bucket(tmp_path, bucket):
    config = with_storage(load_config("gloucester"))
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    client = FakeAnthropic()
    assert summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)["summarized"] == 1
    assert client.calls[0]["messages"][0]["content"][1]["type"] == "document"


def test_bucket_failure_leaves_the_agenda_to_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "make_client", lambda settings: FakeBucket(fail_puts=True))
    config = with_storage(load_config("gloucester"))
    result = fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    assert any("storage" in e for e in result["errors"])
    store = meeting_store.load_store(tmp_path)
    assert not any(m.get("agendas") for m in store.values())


def test_missing_keys_are_reported_per_document(tmp_path, monkeypatch):
    monkeypatch.delenv("STORAGE_ACCESS_KEY_ID", raising=False)
    store = documents.open_documents(with_storage(load_config("gloucester")), tmp_path)
    with pytest.raises(FetchError, match="STORAGE_ACCESS_KEY_ID"):
        store.put("agendas", "1.pdf", b"%PDF-1")


def test_documents_local_keeps_pdfs_in_data_despite_a_bucket(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENTS_LOCAL", "1")
    assert type(documents.open_documents(with_storage(load_config("gloucester")), tmp_path)) is documents.LocalDocuments


def test_upload_moves_local_pdfs_and_keeps_links_working(tmp_path, bucket):
    config = without_storage(load_config("gloucester"))
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    fetch_minutes.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    local = sorted(p.relative_to(tmp_path / "meetings") for p in (tmp_path / "meetings").rglob("*.pdf"))
    assert local

    store = documents.open_documents(with_storage(config), tmp_path)
    # Before the move, links point at the copies still in the repository.
    assert store.url("agendas", "20124.pdf") == "/meetings/agendas/20124.pdf"

    assert documents.upload(store) == {"moved": len(local), "errors": []}
    assert not (tmp_path / "meetings" / "agendas").exists()
    assert sorted(bucket.objects) == sorted(f"gloucester/{p}" for p in local)
    assert store.url("agendas", "20124.pdf") == f"{PUBLIC_URL}/gloucester/agendas/20124.pdf"
    assert store.get("agendas", "20124.pdf").startswith(b"%PDF")
    # Running again finds nothing left to move.
    assert documents.upload(store) == {"moved": 0, "errors": []}


def test_upload_keeps_a_file_the_bucket_did_not_take(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "make_client", lambda settings: FakeBucket(fail_puts=True))
    store = documents.open_documents(with_storage(load_config("gloucester")), tmp_path)
    (tmp_path / "meetings" / "minutes").mkdir(parents=True)
    (tmp_path / "meetings" / "minutes" / "7.pdf").write_bytes(b"%PDF-7")
    result = documents.upload(store)
    assert result["moved"] == 0 and result["errors"]
    assert (tmp_path / "meetings" / "minutes" / "7.pdf").exists()


def test_site_links_to_bucket_copies(tmp_path, bucket, monkeypatch):
    config = with_storage(load_config("gloucester"))
    data = tmp_path / "data"
    fetch_meetings.run(config, FakeCityClient(), data, now=FETCHED_AT)
    fetch_minutes.run(config, FakeCityClient(), data, now=FETCHED_AT)
    monkeypatch.setattr(build_site, "load_config", lambda slug: config)
    # No 311 files in the bucket (pipeline/bucket_data.py), and no request leaves the test.
    monkeypatch.setattr(bucket_data.requests, "get", lambda url, timeout, headers: type("R", (), {"status_code": 404})())
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=data, now=BUILT_AT)
    assert not list(out.rglob("*.pdf"))
    pages = "".join(p.read_text() for p in (out / "meetings").rglob("index.html"))
    assert f'href="{PUBLIC_URL}/gloucester/agendas/20124.pdf"' in pages
    assert f'href="{PUBLIC_URL}/gloucester/minutes/' in pages
    assert 'href="/meetings/agendas/' not in pages and 'href="/meetings/minutes/' not in pages


def test_a_dry_run_reads_the_bucket_publicly_and_keeps_what_it_saves(tmp_path, monkeypatch, bucket):
    """pipeline.update --dry-run: nothing reaches the bucket, whose saves go to the copy of data/ it works in."""
    monkeypatch.setenv("PUBLICK_DRY_RUN", "1")
    monkeypatch.setenv("STORAGE_ACCESS_KEY_ID", "id")
    monkeypatch.setenv("STORAGE_SECRET_ACCESS_KEY", "secret")
    store = documents.open_documents(with_storage(load_config("gloucester")), tmp_path)
    assert type(store) is documents.DryRunDocuments
    store.put("agendas", "a.pdf", b"%PDF-1.7")
    assert (tmp_path / "meetings" / "agendas" / "a.pdf").read_bytes() == b"%PDF-1.7" and not bucket.objects
    assert store.get("agendas", "a.pdf") == b"%PDF-1.7" and store.stored_size("agendas", "a.pdf") is None
    with pytest.raises(FetchError, match="dry run"):
        store.client
    asked = []

    class Response:
        status_code, content = 200, b"%PDF-1.4"

    monkeypatch.setattr("requests.get", lambda url, timeout: asked.append(url) or Response())
    assert store.get("minutes", "m.pdf") == b"%PDF-1.4"
    assert asked == [f"{PUBLIC_URL}/{store.key('minutes', 'm.pdf')}"]


def test_a_dry_run_never_makes_a_bucket_client(monkeypatch):
    monkeypatch.setenv("PUBLICK_DRY_RUN", "1")
    monkeypatch.setenv("STORAGE_ACCESS_KEY_ID", "id")
    monkeypatch.setenv("STORAGE_SECRET_ACCESS_KEY", "secret")
    with pytest.raises(FetchError, match="dry run"):
        documents.make_client(with_storage(load_config("gloucester"))["storage"])


def on_s3(config: dict) -> dict:
    town = copy.deepcopy(config)
    town["storage"] = {"region": "us-east-2", "bucket": "documents", "public_url": PUBLIC_URL}
    return town


@pytest.fixture
def clients(monkeypatch):
    """boto3.client's arguments, for each client made."""
    import boto3

    made = []
    monkeypatch.setattr(boto3, "client", lambda service, **options: made.append((service, options)) or object())
    for name in ("STORAGE_ACCESS_KEY_ID", "STORAGE_SECRET_ACCESS_KEY", "STORAGE_SESSION_TOKEN", "STORAGE_CREDENTIALS"):
        monkeypatch.delenv(name, raising=False)
    return made


def test_a_bucket_on_s3_is_named_by_its_region_and_takes_the_jobs_own_credentials(clients, monkeypatch):
    settings = on_s3(load_config("gloucester"))["storage"]
    assert documents.credentials(settings) is None
    monkeypatch.setenv("STORAGE_CREDENTIALS", "default")
    # Used even where the keys are set too: the job's role, not keys left in its environment for another store.
    monkeypatch.setenv("STORAGE_ACCESS_KEY_ID", "id")
    monkeypatch.setenv("STORAGE_SECRET_ACCESS_KEY", "secret")
    assert documents.credentials(settings) == "default"
    documents.make_client(settings)
    assert clients == [("s3", {"endpoint_url": None, "region_name": "us-east-2"})]


def test_a_bucket_on_s3_takes_a_roles_keys_with_its_session_token(clients, monkeypatch):
    monkeypatch.setenv("STORAGE_ACCESS_KEY_ID", "id")
    monkeypatch.setenv("STORAGE_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("STORAGE_SESSION_TOKEN", "token")
    documents.make_client(on_s3(load_config("gloucester"))["storage"])
    assert clients == [("s3", {"endpoint_url": None, "region_name": "us-east-2", "aws_access_key_id": "id",
                               "aws_secret_access_key": "secret", "aws_session_token": "token"})]


def test_an_endpoints_store_takes_its_keys_in_the_region_auto(clients, monkeypatch):
    settings = with_storage(load_config("gloucester"))["storage"]
    monkeypatch.setenv("STORAGE_ACCESS_KEY_ID", "id")
    monkeypatch.setenv("STORAGE_SECRET_ACCESS_KEY", "secret")
    documents.make_client(settings)
    assert clients == [("s3", {"endpoint_url": "https://account.r2.example", "region_name": "auto",
                               "aws_access_key_id": "id", "aws_secret_access_key": "secret"})]
    # The job's own credentials are Amazon's, never an endpoint's: its keys are still used.
    monkeypatch.setenv("STORAGE_CREDENTIALS", "default")
    assert documents.credentials(settings) == "keys"
    documents.make_client(settings)
    assert clients[1] == clients[0]


@pytest.mark.parametrize("storage, env, error", [
    ({"region": "us-east-2"}, {}, "STORAGE_CREDENTIALS=default"),
    ({}, {"STORAGE_CREDENTIALS": "default"}, "region"),
    ({"region": "auto"}, {"STORAGE_CREDENTIALS": "default"}, "region"),
    ({"region": "us-east-2"}, {"STORAGE_CREDENTIALS": "yes"}, "may only be"),
])
def test_a_bucket_it_cant_reach_is_an_error_saying_why(clients, monkeypatch, storage, env, error):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(FetchError, match=error):
        documents.make_client({"bucket": "documents", "public_url": PUBLIC_URL, **storage})
    assert not clients


def test_an_endpoints_store_is_signed_for_auto_whatever_region_it_inherits(clients, monkeypatch):
    monkeypatch.setenv("STORAGE_ACCESS_KEY_ID", "id")
    monkeypatch.setenv("STORAGE_SECRET_ACCESS_KEY", "secret")
    documents.make_client({**with_storage(load_config("gloucester"))["storage"], "region": "us-east-2"})
    assert clients[0][1]["region_name"] == "auto"
    # A town that moves alone clears the network's endpoint.
    documents.make_client({**on_s3(load_config("gloucester"))["storage"], "endpoint": ""})
    assert clients[1][1]["endpoint_url"] is None and clients[1][1]["region_name"] == "us-east-2"


def test_a_wrong_storage_credentials_is_an_error_even_where_only_reading(monkeypatch):
    monkeypatch.setenv("STORAGE_CREDENTIALS", "Default")
    with pytest.raises(FetchError, match="may only be"):
        documents.credentials(on_s3(load_config("gloucester"))["storage"])


def test_a_files_size_the_bucket_wont_give_is_none_and_warned_of(tmp_path, monkeypatch, capsys):
    from botocore.exceptions import EndpointConnectionError
    answers = {}

    class Bucket:
        def head_object(self, Bucket, Key):
            answer = answers[Key.rsplit("/", 1)[-1]]
            if isinstance(answer, Exception):
                raise answer
            return {"ContentLength": answer}

    monkeypatch.setattr(documents, "make_client", lambda settings: Bucket())
    store = documents.BucketDocuments({"bucket": "documents", "public_url": PUBLIC_URL}, "gloucester", tmp_path)
    answers.update({"a.pdf": 12, "gone.pdf": ClientError({"Error": {"Code": "NoSuchKey"}}, "HeadObject"),
                    "denied.pdf": ClientError({"Error": {"Code": "AccessDenied"}}, "HeadObject"),
                    "down.pdf": EndpointConnectionError(endpoint_url="https://account.r2.example"),
                    "bug.pdf": ZeroDivisionError("a bug")})
    assert store.stored_size("agendas", "a.pdf") == 12
    # Not there: none, and nothing to say.
    assert store.stored_size("agendas", "gone.pdf") is None and capsys.readouterr().out == ""
    # Any other answer, or none: none (the file is saved again), and warned of.
    assert store.stored_size("agendas", "denied.pdf") is None
    assert "agendas/denied.pdf's size couldn't be had (ClientError AccessDenied)" in capsys.readouterr().out
    assert store.stored_size("agendas", "down.pdf") is None
    assert "agendas/down.pdf's size couldn't be had (EndpointConnectionError)" in capsys.readouterr().out
    # Anything else is a fault of this code's, and raised.
    with pytest.raises(ZeroDivisionError):
        store.stored_size("agendas", "bug.pdf")

    # A client that can't be made: none, and the save after says so.
    def no_client(settings):
        raise FetchError("storage: no keys")
    monkeypatch.setattr(documents, "make_client", no_client)
    fresh = documents.BucketDocuments({"bucket": "documents", "public_url": PUBLIC_URL}, "gloucester", tmp_path)
    assert fresh.stored_size("agendas", "a.pdf") is None and capsys.readouterr().out == ""
