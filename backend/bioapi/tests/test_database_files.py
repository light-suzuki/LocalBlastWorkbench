import asyncio
import gzip
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import blast_service as blast
from app.services import db_service as db
from app.services.job_service import Job


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("BLAST_DATABASES_DIR", str(tmp_path))
    return TestClient(create_app())


def test_database_directory_accepts_old_wsl_settings_and_prefers_explicit_override(tmp_path, monkeypatch):
    monkeypatch.delenv("BLAST_DATABASES_DIR", raising=False)
    monkeypatch.setenv("BLASTDB_DIR", str(tmp_path / "legacy"))
    assert blast.normalize_db_prefix("sample.v2") == str(tmp_path / "legacy" / "sample.v2")
    monkeypatch.setenv("BLAST_DATABASES_DIR", str(tmp_path / "current"))
    assert blast.normalize_db_prefix("sample.v2") == str(tmp_path / "current" / "sample.v2")


def test_versioned_prefix_uses_its_own_indexes_and_sidecars(client, tmp_path):
    prefix = tmp_path / "sample.v2"
    for filename in ("sample.psq", "sample.00.idx", "sample.v2.nsq", "sample.v2.gff3", "sample.v2.fasta"):
        (tmp_path / filename).touch()
    assert blast._db_exists(prefix)
    assert not blast._db_exists(prefix, db_type="prot")
    assert blast.infer_db_type(str(prefix)) == "nucl"
    assert blast.infer_db_type(str(tmp_path / "sample.v3")) == "unknown"
    assert not blast._has_megablast_index(prefix)
    assert blast._db_fingerprint(prefix).startswith("sample.v2.nsq:")
    assert blast.guess_db_gff_path(str(prefix)) == tmp_path / "sample.v2.gff3"
    rows = client.get("/blast/local_dbs?db_type=all").json()
    assert {r["label"]: (r["has_fasta"], r["has_annotation"]) for r in rows} == {
        "sample": (False, False), "sample.v2": (True, True)
    }


def test_fallback_cannot_read_another_assembly(client, tmp_path, monkeypatch):
    for name, bases in (("sample", "AAAA"), ("sample.v2", "TTTT")):
        (tmp_path / f"{name}.nsq").touch()
        (tmp_path / f"{name}.fa").write_text(f">chr1\n{bases}\n")
    monkeypatch.setattr(blast, "resolve_entry_for_local_db", lambda db, entry: entry)
    monkeypatch.setattr(blast.subprocess, "run", lambda *a, **kw: CompletedProcess(
        [], 1, "", "DB contains no accession info"
    ))
    assert blast.fetch_sequence_local_db("sample.v2", "chr1", 1, 4) == "TTTT"
    (tmp_path / "sample.v2.fa").unlink()
    with pytest.raises(blast.BlastNotFoundError):
        blast.fetch_sequence_local_db("sample.v2", "chr1", 1, 4)


def test_deleting_scanned_db_preserves_other_files_and_databases(client, tmp_path):
    keep = {"sample.v2.nsq", "sample.v2.fasta", "sample.notes", "sample.fasta", "sample.psq"}
    for filename in keep | {"sample.nsq", "sample.nin"}:
        (tmp_path / filename).write_text("keep")
    (tmp_path / "sample.backups").mkdir()
    assert db.scan_and_register_existing() == 2
    response = client.delete("/admin/dbs/sample")
    assert response.status_code == 200
    assert response.json()["files_removed"] == 2
    assert {p.name for p in tmp_path.iterdir()} == keep | {"sample.backups", "registry.json"}
    assert [item.id for item in db.load_registry()] == ["sample.v2"]


@pytest.mark.parametrize("broken", [False, True])
def test_scanned_protein_db_does_not_own_a_structure_with_the_same_name(client, tmp_path, broken):
    for ext in ("psq", "pin", "phr", "pdb"):
        (tmp_path / f"model.{ext}").write_text(f"original {ext}")
    db.scan_and_register_existing()
    if broken:
        (tmp_path / "registry.json").write_text("incomplete")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    response = client.delete("/admin/dbs/model")
    assert response.status_code == (500 if broken else 409)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


@pytest.mark.parametrize(("kind", "extra"), [
    ("p", "psd"), ("p", "pto"), ("n", "ndb"), ("n", "njs"), ("n", "fasta"),
])
def test_untracked_sidecar_blocks_deletion_before_core_files_change(client, tmp_path, kind, extra):
    for suffix in ("hr", "in", "sq"):
        (tmp_path / f"model.{kind}{suffix}").touch()
    (tmp_path / f"model.{extra}").write_text("preserve")
    db.scan_and_register_existing()
    if extra == "fasta":
        legacy = db.load_registry()[0]
        legacy.source_url = "https://example.org/model.fa"
        db.save_registry([legacy])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    response = client.delete("/admin/dbs/model")
    assert response.status_code == 409
    assert f"model.{extra}" in response.json()["detail"]
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


@pytest.mark.parametrize("replaced", [False, True])
def test_only_unchanged_generated_files_can_be_deleted(client, tmp_path, replaced):
    stage = tmp_path / "stage"
    stage.mkdir()
    for ext in ("psq", "pin", "phr", "pdb", "psd", "fasta"):
        (stage / f"model.{ext}").write_text("generated")
    db._publish_download(stage, db.DbRegistryItem(
        id="model", name="Model", db_type="prot", created_at="2026-01-01",
        source_url="https://example.org/model.fa", file_path=str(tmp_path / "model"),
    ))
    stage.rmdir()
    assert "generated_files" not in client.get("/admin/dbs").json()[0]
    if replaced:
        (tmp_path / "model.pdb").write_text("different structure")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    response = client.delete("/admin/dbs/model")
    if replaced:
        assert response.status_code == 409
        assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    else:
        assert response.status_code == 200
        assert response.json()["files_removed"] == 6
        assert set(tmp_path.iterdir()) == {tmp_path / "registry.json"}


@pytest.mark.parametrize("managed", [False, True])
def test_fasta_named_database_does_not_borrow_its_neighbours_source(client, tmp_path, managed):
    for name in ("sample", "sample.fasta"):
        (tmp_path / f"{name}.nsq").touch()
        (tmp_path / f"{name}.fasta").write_text(name)
        if managed:
            db.add_to_registry(db.DbRegistryItem(
                id=name, name=name, created_at="2026-01-01",
                source_url="https://example.org/data.fa", file_path=str(tmp_path / name),
            ))
    db.scan_and_register_existing()
    child = tmp_path / "sample.fasta"
    source = tmp_path / "sample.fasta.fasta"
    assert blast._find_fasta_for_db(child) == source
    assert blast._resolve_cuda_db_fasta(str(child)) == str(source)
    assert blast._find_fasta_for_db(tmp_path / "sample") == child
    (tmp_path / "registry.json").write_text("incomplete")
    assert blast._find_fasta_for_db(child) is None
    with pytest.raises(blast.BlastExecutionError):
        blast._resolve_cuda_db_fasta(str(child))
    source.unlink()
    assert blast._find_fasta_for_db(child) is None
    (tmp_path / "registry.json").unlink()
    assert blast._find_fasta_for_db(child) is None


def test_ambiguous_fasta_files_are_not_selected_by_extension_order(client, tmp_path):
    prefix = tmp_path / "other"
    (tmp_path / "other.fa").touch()
    (tmp_path / "other.fasta").touch()
    assert blast._find_fasta_for_db(prefix) is None
    with pytest.raises(blast.BlastExecutionError):
        blast._resolve_cuda_db_fasta(str(prefix))
    assert blast._find_fasta_for_db(tmp_path / "other.fa") == tmp_path / "other.fa"


def test_delete_error_keeps_registry_for_retry(client, tmp_path, monkeypatch):
    index = tmp_path / "busy.nsq"
    index.touch()
    db.scan_and_register_existing()
    original = Path.unlink

    def unlink(path, *args, **kwargs):
        if path == index:
            raise PermissionError("busy")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    assert client.delete("/admin/dbs/busy").status_code == 500
    assert [item.id for item in db.load_registry()] == ["busy"]


@pytest.mark.parametrize(("kind", "db_type"), [("n", "nucl"), ("p", "prot")])
@pytest.mark.parametrize("requested", ["sample", "sample.00"])
def test_split_database_deletion_is_rejected_before_any_changes(
    client, tmp_path, kind, db_type, requested
):
    for filename in (
        f"sample.{kind}al", f"sample.{kind}db", "sample.fasta",
        f"sample.00.{kind}sq", f"sample.01.{kind}sq", f"sample.v2.{kind}sq",
    ):
        (tmp_path / filename).write_text("keep")
    db.scan_and_register_existing()
    db.add_to_registry(db.DbRegistryItem(
        id="sample", name="Sample", db_type=db_type, created_at="2026-01-01",
        source_url="https://example.org/file.fa",
    ))
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    response = client.delete(f"/admin/dbs/{requested}")
    assert response.status_code == 409
    assert "volume" in response.json()["detail"]
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_numbered_sibling_never_gets_deleted_even_without_alias(client, tmp_path):
    for name in ("sample.nsq", "sample.00.nsq", "sample.v2.nsq"):
        (tmp_path / name).touch()
    db.scan_and_register_existing()
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert client.delete("/admin/dbs/sample").status_code == 409
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_broken_registry_is_not_overwritten(client, tmp_path):
    (tmp_path / "new.nsq").touch()
    registry = tmp_path / "registry.json"
    registry.write_text("incomplete")
    assert client.post("/admin/dbs/index_existing", json={}).status_code == 500
    assert registry.read_text() == "incomplete"


def test_duplicate_registry_entries_cannot_authorize_removal(client, tmp_path):
    (tmp_path / "sample.nsq").touch()
    (tmp_path / "sample.fasta").touch()
    db.scan_and_register_existing()
    item = db.load_registry()[0]
    db.save_registry([item, item])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert client.delete("/admin/dbs/sample").status_code == 500
    assert blast._find_fasta_for_db(tmp_path / "sample") is None
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_download_uses_compression_bytes_and_preserves_neighbours(client, tmp_path, monkeypatch):
    async def download(url, dest, **kwargs):
        dest.write_bytes(gzip.compress(b">seq\nACGT\n"))

    def build(fasta, db_type, name, prefix):
        assert fasta.read_bytes() == b">seq\nACGT\n"
        Path(f"{prefix}.nsq").touch()

    monkeypatch.setattr(db, "download_file", download)
    monkeypatch.setattr(db, "run_makeblastdb", build)
    job = Job(id="fake", kind="download")
    url = "https://example.org/data.fa.gz?version=2"
    asyncio.run(db.download_and_index_task(job, url, "Sample", "sample.v2", "nucl"))
    assert (tmp_path / "sample.v2.fasta").is_file()
    assert client.delete("/admin/dbs/sample.v2").json()["files_removed"] == 2
    assert set(tmp_path.iterdir()) == {tmp_path / "registry.json"}


@pytest.mark.parametrize("failure", ["build", "collision", "registry"])
def test_failed_build_never_publishes_partial_files(client, tmp_path, monkeypatch, failure):
    async def download(url, dest, **kwargs):
        dest.write_bytes(b">seq\nACGT\n")

    def build(fasta, db_type, name, prefix):
        Path(f"{prefix}.nsq").write_text("new data")
        if failure == "build":
            raise RuntimeError("index failed")

    def fail_save(items):
        raise PermissionError("registry write failed")

    existing = tmp_path / "test.nsq"
    if failure == "collision":
        existing.write_text("existing data")
    if failure == "registry":
        monkeypatch.setattr(db, "_save_registry_unlocked", fail_save)
    monkeypatch.setattr(db, "download_file", download)
    monkeypatch.setattr(db, "run_makeblastdb", build)
    job = Job(id="fake", kind="download")
    with pytest.raises((RuntimeError, FileExistsError, PermissionError)):
        asyncio.run(db.download_and_index_task(job, "https://example.org/file.fa", "Test", "test", "nucl"))
    if failure == "collision":
        assert existing.read_text() == "existing data"
        assert set(tmp_path.iterdir()) == {existing}
    else:
        assert not list(tmp_path.iterdir())
