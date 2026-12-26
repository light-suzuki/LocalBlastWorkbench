"""
ローカル BLAST DB（makeblastdb）をダウンロード・登録するユーティリティ。

- 単体利用前提のため認証はしない（UI 側でしか触れない想定）
- ただしファイル書き込み・外部URL取得を伴うため、例外・進捗・後始末は丁寧に扱う
"""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from ..core.paths import blast_databases_dir
from ..models.schemas import DbRegistryItem

logger = logging.getLogger(__name__)

_REGISTRY_LOCK = threading.Lock()


class RegistryError(RuntimeError):
    """The registry exists but cannot be loaded safely."""


class DatabaseOwnershipError(RuntimeError):
    """File ownership is ambiguous, so the database must be left intact."""


class SplitDatabaseError(DatabaseOwnershipError):
    """A database alias or numbered volume cannot be safely removed in isolation."""


def get_registry_path() -> Path:
    return blast_databases_dir() / "registry.json"


def _load_registry_unlocked() -> list[DbRegistryItem]:
    p = get_registry_path()
    try:
        with p.open("r", encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, list):
                raise ValueError("Expected a list of databases")
            items = [DbRegistryItem(**item) for item in data]
            if len({item.id for item in items}) != len(items):
                raise ValueError("Duplicate database IDs")
            return items
    except FileNotFoundError:
        return []
    except (OSError, TypeError, ValueError) as exc:
        raise RegistryError("Cannot read registry.json. Check the file before retrying.") from exc


def load_registry() -> list[DbRegistryItem]:
    with _REGISTRY_LOCK:
        return _load_registry_unlocked()


def _save_registry_unlocked(items: list[DbRegistryItem]) -> None:
    p = get_registry_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    data = [item.model_dump() for item in items]
    # Atomic write: write to tmp file and replace.
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=str(p.parent),
        prefix=f".{p.name}.",
        suffix=".tmp",
        delete=False,
    ) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
        tmp_name = f.name
    os.replace(tmp_name, p)

def save_registry(items: list[DbRegistryItem]) -> None:
    with _REGISTRY_LOCK:
        _save_registry_unlocked(items)

def add_to_registry(item: DbRegistryItem) -> None:
    with _REGISTRY_LOCK:
        items = _load_registry_unlocked()
        # Remove existing with same ID if any
        items = [x for x in items if x.id != item.id]
        items.append(item)
        _save_registry_unlocked(items)


def _check_single_database(base: Path, db_id: str, kind: str) -> None:
    # A numbered part can also be an independently registered database.
    parent, _, number = db_id.rpartition(".")
    numbered = bool(parent and len(number) >= 2 and number.isdecimal())
    for file in base.iterdir():
        prefix, ext = file.stem, file.suffix
        if ext == f".{kind}al" and (prefix == db_id or (numbered and prefix == parent)):
            raise SplitDatabaseError("Cannot delete a database alias or one of its volumes.")
        if ext not in (f".{kind}sq", f".{kind}hr", f".{kind}in"):
            continue
        root, _, part = prefix.rpartition(".")
        if len(part) >= 2 and part.isdecimal() and (
            root == db_id or (numbered and root == parent and part != number)
        ):
            raise SplitDatabaseError("Cannot delete a database with ambiguous numbered volumes.")


def file_identity(path: Path) -> tuple[int, int, int, int]:
    st = path.lstat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def delete_registered_db(db_id: str) -> int | None:
    """Remove only files belonging to this exact prefix and database type."""
    with _REGISTRY_LOCK:
        items = _load_registry_unlocked()
        target = next((item for item in items if item.id == db_id), None)
        if target is None:
            return None

        base = blast_databases_dir()
        kind = "p" if target.db_type == "prot" else "n"
        _check_single_database(base, db_id, kind)
        core = [base / f"{db_id}.{kind}{suffix}" for suffix in ("hr", "in", "sq")]
        sidecars = ("db", "ot", "tf", "to", "js", "og", "os", "si", "sd", "ni", "nd")
        files = core + [base / f"{db_id}.{kind}{suffix}" for suffix in sidecars]
        if target.source_url:
            # Only a Workbench download owns its source FASTA.
            files.append(base / f"{db_id}.fasta")

        # Without a download record only the three core indexes are identifiable.
        # Check the complete deletion set before the first unlink.
        verified = []
        for path in files:
            try:
                identity = file_identity(path)
            except FileNotFoundError:
                continue
            if target.generated_files or path not in core:
                if target.generated_files.get(path.name) != identity:
                    raise DatabaseOwnershipError(f"Cannot verify ownership of {path.name}. No files deleted.")
            verified.append(path)

        removed = 0
        for path in verified:
            try:
                path.unlink()
            except FileNotFoundError:
                continue
            removed += 1
        _save_registry_unlocked([item for item in items if item.id != db_id])
        return removed


def get_db_path(db_id: str) -> Path:
    base = blast_databases_dir()
    result = (base / db_id).resolve()
    # Prevent path traversal: resolved path must stay within the base directory
    if not str(result).startswith(str(base.resolve())):
        raise ValueError(f"Invalid db_id (path traversal detected): {db_id}")
    return result


async def download_file(
    url: str,
    dest_path: Path,
    *,
    progress_callback: Callable[[float], Awaitable[None]] | None = None,
) -> None:
    timeout = httpx.Timeout(120.0)
    headers = {"User-Agent": "EnsemblBioAPIWorkbench/0.1 (personal localhost)"}
    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout, headers=headers) as client:
        async with client.stream("GET", url) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length", 0))
            downloaded = 0

            with dest_path.open("wb") as f:
                async for chunk in resp.aiter_bytes():
                    f.write(chunk)
                    downloaded += len(chunk)
                    if progress_callback and total > 0:
                        await progress_callback(downloaded / total)


def decompress_gzip(src: Path, dest: Path) -> None:
    with gzip.open(src, "rb") as f_in:
        with dest.open("wb") as f_out:
            shutil.copyfileobj(f_in, f_out)


def _makeblastdb_timeout_sec() -> float | None:
    """Return makeblastdb subprocess timeout in seconds.

    Configurable via ``MAKEBLASTDB_TIMEOUT_SEC`` env var.
    ``0`` means *unlimited* (returns ``None``).
    Default is ``0`` (no limit) — large genome indexing can take hours.
    """
    raw = os.environ.get("MAKEBLASTDB_TIMEOUT_SEC", "0")
    try:
        val = int(raw)
    except (ValueError, TypeError):
        return None
    return None if val <= 0 else float(val)


def run_makeblastdb(fasta_path: Path, db_type: str, title: str, out_prefix: Path) -> None:
    cmd = [
        "makeblastdb",
        "-in", str(fasta_path),
        "-dbtype", db_type,
        "-title", title,
        "-out", str(out_prefix),
        "-parse_seqids"
    ]
    logger.info("Running makeblastdb: %s", " ".join(cmd))
    timeout = _makeblastdb_timeout_sec()
    proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"makeblastdb failed (rc={proc.returncode}): {proc.stderr.strip()}")


async def download_and_index_task(job: Any, url: str, name: str, db_id: str, db_type: str) -> dict[str, object]:
    """
    Job worker function (async).

    NOTE:
    - job は job_service.Job を想定するが、循環importを避けるため Any にしている。
    """
    work_dir = blast_databases_dir()
    work_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=work_dir) as staging:
        stage = Path(staging)
        temp_download = stage / "download.tmp"
        final_fasta = stage / f"{db_id}.fasta"

        # 1. Download
        job.update(progress=0.1, message="Downloading FASTA...")

        async def on_progress(p: float) -> None:
            job.raise_if_cancel_requested()
            # Map 0.1 -> 0.6
            job.update(progress=0.1 + (p * 0.5), message=f"Downloading... {int(p*100)}%")

        await download_file(url, temp_download, progress_callback=on_progress)
        job.raise_if_cancel_requested()

        # URLs can include queries, and HTTP clients may already have decoded gzip.
        with temp_download.open("rb") as stream:
            compressed = stream.read(2) == b"\x1f\x8b"
        if compressed:
            job.update(progress=0.6, message="Decompressing...")
            await asyncio.to_thread(decompress_gzip, temp_download, final_fasta)
            temp_download.unlink()
        else:
            temp_download.rename(final_fasta)

        # 3. Makeblastdb
        job.raise_if_cancel_requested()
        job.update(progress=0.7, message="Building BLAST index (makeblastdb)...")
        await asyncio.to_thread(run_makeblastdb, final_fasta, db_type, name, stage / db_id)

        job.raise_if_cancel_requested()
        job.update(progress=0.9, message="Registering DB...")
        item = DbRegistryItem(
            id=db_id,
            name=name,
            db_type=db_type,
            source_url=url,
            created_at=datetime.now(timezone.utc).isoformat(),
            file_path=str(work_dir / db_id)
        )
        await asyncio.to_thread(_publish_download, stage, item)

        job.update(progress=1.0, message="Completed")
        return {"status": "success", "db_id": db_id}


def _publish_download(stage: Path, item: DbRegistryItem) -> None:
    # Stage within the database directory so publication never crosses filesystems.
    with _REGISTRY_LOCK:
        items = _load_registry_unlocked()
        files = list(stage.iterdir())
        if any(existing.id == item.id for existing in items) or any(
            os.path.lexists(stage.parent / file.name) for file in files
        ):
            raise FileExistsError(f"Database files already exist for {item.id}. Choose another name.")
        published = []
        try:
            for file in files:
                destination = stage.parent / file.name
                file.rename(destination)
                published.append(destination)
            item.generated_files = {p.name: file_identity(p) for p in published}
            _save_registry_unlocked([*items, item])
        except Exception:
            for file in published:
                file.rename(stage / file.name)
            raise


def scan_and_register_existing() -> int:
    """Scan directory and add missing DBs to registry"""
    base = blast_databases_dir()
    if not base.exists():
        return 0

    with _REGISTRY_LOCK:
        items = _load_registry_unlocked()
        known_ids = {item.id for item in items}
        added = 0
        for pattern, db_type in (("*.nsq", "nucl"), ("*.psq", "prot")):
            for index in base.glob(pattern):
                db_id = index.stem
                if db_id in known_ids or not index.is_file():
                    continue
                items.append(DbRegistryItem(
                    id=db_id,
                    name=f"{db_id} (Auto-detected)",
                    db_type=db_type,
                    created_at=datetime.now(timezone.utc).isoformat(),
                    file_path=str(base / db_id),
                ))
                known_ids.add(db_id)
                added += 1
        if added:
            _save_registry_unlocked(items)
        return added

