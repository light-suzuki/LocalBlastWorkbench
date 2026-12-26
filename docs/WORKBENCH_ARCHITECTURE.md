# Research workflow workbench

Sequence Workbench is the upper application for breeding and gene research.
The Workflow entry can send the target sequence directly to PCR design/screening.
FASTA names and separate records are preserved. Sequence handoffs specify their
destination so previously opened hidden tabs do not consume another tool's input.
It presents research goals, sequence/gene context, experiment inputs, visualization
and saved results. It combines existing open-source engines rather than rebuilding
each engine in React. New tabs require a distinct research goal, not a new library.

PrimerBLAST OSS is an embedded Python engine, also usable by its standalone CLI.
Workbench imports the package directly; it does not require a second web server,
iframe or browser automation. There is no reverse dependency on Workbench.

```text
Workbench GUI / agent CLI
        -> Workbench application and jobs
        -> PrimerBLAST OSS -> Primer3 / BLAST+ -> user-managed local data
        -> other sequence / annotation / restriction services
```

All existing Primer3 design consumers (primers, exon/sequencing primers and CAPS)
use the engine's compatibility adapter with the previous input settings and
1-based API output coordinates. This avoids silently changing established assay
conditions. Workbench no longer owns a copy of the Primer3 subprocess/parser.

The PrimerBLAST tab runs the engine's full design/specificity workflow in an
existing Workbench background job. Its screen only displays engine results;
it no longer classifies primer BLAST hits with a separate frontend algorithm.
`primerblast.design` exposes the same workflow through the local agent CLI.
Search completeness and Wet-unverified evidence remain visible. Expected-size
products are classified by size, not proof of genomic target identity.

Cancellation is cooperative at the design/search boundary. It does not immediately
terminate an active native subprocess. Existing reference registration, general
BLAST, CAPS and sequence analysis remain Workbench responsibilities. CAPS-specific
comparison logic and older primer-lookup views have not all been migrated.

Install backend dependencies from `backend/bioapi/requirements.txt`; the engine is
pinned to a public Git commit. Do not copy engine source into Workbench or use
private absolute paths as package dependencies. Keep genome/annotation/DB data
outside Git. Ordinary design and screening do not create or modify databases.

## Local database files

DB Manager scans the directory selected by `BLAST_DATABASES_DIR`, which defaults
to `~/.sequence_workbench/blast_databases` in WSL. Preserve the complete prefix,
including dots. For example, `sample.v2.nsq`, `sample.v2.fasta` and `sample.v2.gff3`
belong to `sample.v2`. If `blastdbcmd` cannot retrieve a sequence, the FASTA
fallback requires a matching prefix or the input FASTA itself as the prefix.
For a downloaded DB named `sample.fasta`, the source is `sample.fasta.fasta`.
If the registry cannot be read or multiple candidate files remain, the
workbench declines to guess which source to use.

### Deleting a database / DBの削除

For a scan or older registry entry without `generated_files`, DB Manager can
remove only the matching core indexes (`.nsq`, `.nhr`, `.nin` for nucleotide
databases or `.psq`, `.phr`, `.pin` for proteins). A scanned database's source
FASTA and annotations stay in place. For new downloads, each file selected
for deletion must still match the file identity recorded at creation.

HTTP 409 means deletion stopped before any file changed. This includes an
unverified additional file in the deletion set, such as `.psd`, `.ndb` or a
legacy download's `.fasta`, as well as ambiguous aliases and volumes. Back up
the directory and `registry.json`, then inspect the reported file and its
origin. If you can identify every file, stop the workbench, move the extra
files to a separate backup directory, restart and retry the single DB deletion.
Keep the backup and restore any unrelated files without overwriting existing
ones. Leave unresolved or multi-volume sets intact.

スキャン登録と旧版の記録では、削除できるのは該当する種類の中核索引3種だけです。
削除候補に所有を確認できないファイルがあると、変更前に HTTP 409 で停止します。
フォルダ全体と `registry.json` をバックアップし、表示されたファイルの由来を確認してください。
単一DBで全ファイルを特定できた場合のみ、アプリを停止し、追加ファイルを別の場所に保管してから
再起動し、削除を再試行できます。別用途のファイルは上書きせず復元してください。
所有が不明な場合や分割DBはそのまま残してください。
