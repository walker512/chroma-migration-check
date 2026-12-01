# Chroma Migration Check

**Same record count does not mean the same collection.** This offline Python
CLI compares dense-record snapshots of one source and one target collection.
It verifies independently recorded counts, rejects duplicate IDs, and reports
missing/extra IDs and changes to documents, metadata, or dense embeddings
without echoing any record contents or fingerprints.

Chroma's [official Cloud wind-down notice](https://www.trychroma.com/cloud-wind-down)
lists Dec 7, 2026 for writes to stop and Dec 22, 2026 for reads to stop. It
does not announce an end to open-source ChromaDB. This tool is independent;
it does not perform cloud exports or migration. Check the official notice
for timeline changes.

## Try it with synthetic pages

Python 3.10+, no third-party packages or outbound connections. In a private
working directory with an unused output filename:

```sh
python3 chroma_migration_check.py snapshot examples/source-page.json --count 2 --output source.ndjson
python3 chroma_migration_check.py snapshot examples/target-page.json --count 2 --output target.ndjson
python3 chroma_migration_check.py compare source.ndjson target.ndjson --source-count 2 --target-count 2
```

The example intentionally returns **1**: both collections have two records,
but one ID is missing, one is extra, and the shared record's vector changed.
Compare `source.ndjson` to itself for a passing example. Run tests with
`python3 -m unittest discover -v`.

## Use it on authorized snapshots

1. Pick corresponding collections. Freeze or redirect writes and wait until
   reads reflect the final changes. Independently record the source and target
   counts; don't derive them from the saved pages. When paginating, use a
   consistent source view, reconcile page coverage and retain your own provenance.
2. Using your authorized tooling and the
   [Chroma Collection.get contract](https://github.com/chroma-core/chroma/blob/main/chromadb/api/models/Collection.py),
   save the results locally as JSON pages. Explicitly include documents,
   metadatas and embeddings (embeddings aren't returned by default). Each page
   must have aligned JSON arrays `ids`, `documents`, `metadatas`, and
   `embeddings`; additional top-level fields are ignored. Convert SDK-native
   array objects to JSON arrays in your own export path.
3. Run `snapshot page_1.json page_2.json ... --count N --output source.ndjson`
   and repeat for the target. Pass the independently recorded counts again to
   `compare`. On **0**, check retrieval and routing separately before cutover.
   On **1**, investigate drift; on **2**, repair input or incomplete coverage.
4. Use deployment-specific checks for metric, filters and top-k retrieval,
   verify the app no longer points at the retired service, and remove or rotate
   old credentials via official controls. The CLI makes none of these changes.

The NDJSON format is **this repository's interchange format**, not a vendor
backup: first line `{"format":"dense-record-snapshot/v1"}`, then one record per
line containing `id`, `document` (string or null), `metadata` (JSON object
or null), `embedding` (nonempty array of finite numbers). Missing fields are
errors, not null. The converter was tested with synthetic Get-shaped pages,
not with direct access to a live Cloud or self-hosted deployment.

## Comparison and limits

- Order of records and metadata object keys doesn't matter; array order,
  metadata types and document whitespace do. Embeddings compare after
  conversion to IEEE-754 binary64 (signed zero compares equal) with no
  tolerance. Different encodings that round to the same binary64 value agree.
  Scalar counts are reported; raw values and fingerprints are not.
- One fixed dense vector dimension per snapshot. Up to 100,000 rows and
  256 MiB per input, 1 MiB per snapshot line, 8 MiB per saved page, and
  65,536 vector dimensions. The comparator retains record fingerprints in
  memory, not documents or vectors.
- Matching means the supplied dense records match under these rules.
  It is **not** proof of provenance, consistency during concurrent writes,
  vector index/ranking parity, sparse fields, media/URIs, collection
  configuration, access control or an application's cutover.
- Pages and snapshots contain source data. Keep them private, don't put
  credentials in them, and never commit them; use a private output directory.
  Snapshot conversion refuses existing output paths and commits only valid
  results, using a same-directory temporary file and a hard link. It needs a
  filesystem supporting hard links (typically local NTFS or standard Unix
  filesystems). A crash may leave a private temporary file.

MIT · walker512
