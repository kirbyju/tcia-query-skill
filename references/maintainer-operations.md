# Maintainer Operations

This reference is for repository and snapshot maintainers, not normal public-agent queries.

## WordPress API v2.5 ingestion

The snapshot builder requests `include_hidden=1` on every page of `collections`
and `analysis-results` so raw `wordpress_records` retains hidden identities and
their relationships. The same parameter applies to `collections/licenses` if
queried. WordPress v2.5 otherwise omits hidden records and hidden relationship
targets, and counts only the returned population in `total` and `total_pages`.
The builder follows `total_pages` and rejects an explicitly false or malformed
`include_hidden` response mode; absence of that field remains compatible with
older servers. Public discovery views and exports continue excluding hidden
datasets. Hidden metadata retention is not public publication approval.

v2.5 fixes the Analysis Result `related_collections` accumulation defect,
deduplicates relationship IDs, and returns `[]` for empty relationships,
citations, and downloads. Use structured relationship IDs/objects for explicit
dataset associations; `collections` HTML supplies source-data narrative and
`program` lists represent program membership, not derivation. Do not use v1 or
parse HTML merely to work around the fixed accumulation bug on a verified v2.5
server. An unknown `posts/{slug}` now returns 404; it does not prove withdrawal
or absence from a different source generation.

## Curator review of hidden datasets

Use this workflow only for an explicit request to review a hidden, staged,
retired, or pre-release dataset. Ordinary MCP/REST discovery remains visible-only;
a missing result does not automatically trigger a hidden-record search.

Search an existing validated local snapshot by exact short title:

```bash
python3 scripts/tcia_wordpress_search.py \
  --snapshot-db /absolute/path/to/tcia_snapshot.sqlite \
  --short-title "DATASET_SHORT_TITLE" --include-hidden --json
```

The command retains visibility flags and warns on stderr when returning hidden
records; stdout remains JSON. Report the snapshot generation and timestamp.

If current source metadata is needed, query the appropriate WordPress
`/api/v2/collections/` or `/api/v2/analysis-results/` endpoint with
`include_hidden=1`. Follow `total_pages` and select the requested exact post ID
or short title locally; do not assume slug filtering works. Check the returned
`include_hidden` mode when present, and record `hide_from_browse_table` and the
retrieval time. Identify this as a live source check, separate from snapshot
evidence. Do not download a full bundle solely for this lookup.

Label hidden results **Hidden — curator review only** and keep them separate
from published recommendations. Hidden can mean staged or retired; it does not
establish readiness or grant data access. The public `include_hidden` option is
not authentication: confidential pre-release content must not rely on the browse
flag for protection.

Use `curate-tcia-wordpress-metadata` for metadata QC. This lookup does not change
visibility, publish content, or authorize payload transfers.

## Build And Validate

Manifest-backed clinical inheritance also supplies explicit patient-to-source
crosswalks to Participant Inventory. The inventory verifies the inherited fact's
relationship, source identity, and hash-bound manifest evidence before linking
that exact dataset-qualified participant. This keeps migrated IDC search/cart
URLs from retiring source links simply because the URL no longer names the
Collection. A dataset relationship or a matching bare identifier alone does not
authorize this path.

```bash
python3 scripts/tcia_snapshot.py build --out cache/tcia_snapshot.sqlite --gzip-out dist/tcia_snapshot.sqlite.gz --manifest-out dist/tcia_snapshot_manifest.json --exports-dir dist
python3 scripts/tcia_snapshot.py validate --db cache/tcia_snapshot.sqlite
python3 scripts/tcia_v2_bundle.py install --profile research_core
python3 scripts/tcia_v2_bundle.py install --profile research_detail
python3 scripts/tcia_v2_bundle.py install --profile audit_support
python3 scripts/tcia_v2_bundle.py prune
```

The bundle installer reports download, decompression/hash, SQLite integrity, and
foreign-key check timings to stderr; stdout remains the JSON result. A fresh
install validates the complete staged generation before its atomic rename and
activation. It does not repeat full SQLite integrity checks per asset or
immediately after renaming the same files. Post-install pruning reuses full
verification performed in the same install invocation only when the generation
inode, exact file set, file identities, modes, sizes, and nanosecond modification
and change times still match. Changed files and other generations receive full
verification. This evidence stays in memory: separate install, inspect, prune,
and rollback invocations validate independently. Full integrity and foreign-key
checks remain enabled; no larger SQLite page-cache setting is applied.

Top-level source health distinguishes live acquisition warnings from retained
diagnostic inventory. `warning_count` counts current source-acquisition warning
messages that may affect freshness. `diagnostic_warning_count` counts stable
component QC/build-warning rows, while `diagnostic_warning_components` records
their component-scoped count and content digest. For clinical metadata the
component manifest also publishes warning-type counts and a digest over the
sorted warning rows. Operators can therefore tell an unchanged known inventory
from new warning content without downloading the clinical database or treating
all retained QC rows as degraded source health.

`prune` is a dry run unless `--apply` is supplied. It removes only obsolete installer-owned files recorded by receipts; it does not remove arbitrary `outputs/`, `dist/`, or maintainer build directories.

Use `scripts/tcia_participant_inventory.py`, `scripts/tcia_public_non_dicom_metadata.py`, `scripts/tcia_controlled_access_metadata.py`, `scripts/tcia_clinical_metadata.py`, and `scripts/tcia_correction_registry.py` to build or audit their focused components. The authoritative bundle manifest carries component hashes, decompressed SQLite hashes, schemas, profiles, fingerprints, and provenance. The source workflow imports a prior correction registry only after validating it against both the prior top manifest and immutable GitHub release. It uses `stage-prior` to validate a supported historical schema, copy it read-only into a fresh current-schema database, and strictly validate the upgraded result before linking the prior release or ingesting current inputs. It then packages a deterministic gzip from the exact staged snapshot. The new registry does not link to the top manifest being built; only previously published immutable releases may be linked, avoiding a fingerprint cycle.

Controlled-access public source downloads are streamed to a temporary file and
atomically installed only after completion. The producer allows 30 seconds of
socket inactivity, 300 seconds total across retries, and 1 GiB per artifact;
the complete build step has a 30-minute Actions timeout. Progress logs identify
the dataset, route, role, status, byte count, and elapsed time without printing
the source URL. A timeout, oversize response, or partial transfer is recorded as
a source error and remains blocked by `--require-complete-sources`.

The source workflow reconciles every PathDB collection label with current
WordPress identity immediately after snapshot validation. One exact visible
identity is accepted. One exact hidden identity is quarantined only when its
record ID, short title, DOI, lifecycle state, and exclusion disposition match
the reviewed `references/pathdb_hidden_dataset_dispositions_v1.json` registry.
The preflight emits a warning with the WordPress identity, reviewed lifecycle
state, visibility, and affected PathDB row count, and downstream public
non-DICOM and Participant Inventory builders exclude those rows without
blocking unrelated updates. A hidden identity without an exact reviewed
disposition remains an error, as do missing or ambiguous WordPress identities.
The JSON report is retained in both diagnostics and validated source-input
artifacts as `pathdb_wordpress_identity_preflight.json`.

This staged-hidden path is not a publication waiver. Raw source observations
remain preserved in the snapshot, while release-facing derived artifacts accept
PathDB rows only after WordPress makes the uniquely matched dataset visible.
WordPress API v2.5 `include_hidden=1` establishes raw identity and browse-table
visibility, but it does not establish why a record is hidden; the reviewed
registry distinguishes waiting-for-approval and retired lifecycle states.

### Hosted runner storage

The full downstream build validates the preceding immutable release before it
expands the public non-DICOM research/audit companions and Participant Inventory.
After successful hash/release validation and decompression, the workflow removes
the two public non-DICOM prior-release gzip copies because that pair is always
rebuilt on a full downstream run. Their decompressed databases remain the
comparison baseline. The Participant Inventory research/audit gzip pair remains
available until the participant planner chooses verified paired reuse or rebuild;
either path leaves one complete current pair before bundle validation. Fresh
source-component gzip files and the preceding top manifest are retained because
they remain release, staging, or reuse-verification inputs.

The workflow also purges the pip download cache after the one dependency install
and records filesystem plus targeted `cache`/`dist` usage immediately before
assembly. Its capacity preflight requires free space equal to the two expanded
public non-DICOM baseline inputs plus 2 GiB for the copied assembly and SQLite's
file-backed temporary state. A capacity failure stops before materialization and
cannot reach semantic approval or publication steps.

### Local resumable verification

The October 21 manifest-scope candidate from producer `4cd8d4e` was reviewed
against retained run `39671942995`: all 9,369 participant row hashes exactly
match an independently rebuilt, source-verified prediction. Four additional
pathology download-summary changes match published WordPress titles and
structured categories; file-grain rows, counts, sizes, and routes are unchanged.
All 501 NLST source links and their curated group assignments remain intact.
The six appended exact batches bind this finite review; the original producer
and retained payloads remain fixed during resume. Complete review receipt SHA-256:
`4fe96f16e8f5424bf84400025992eb9cfccf6b8e4f8c31cec303bce3c1809e11`.

The stable public release is one atomic, fingerprinted bundle. Do not publish a
clinical, public non-DICOM, or Participant Inventory replacement independently
under the moving stable tag: the component manifests and cross-component
identity checks describe one input generation.

The resume workflow accepts an optional `semantic_review_commit` after the
retained full candidate fails its late semantic gate. It verifies the candidate
run's producer, workflow, and failed conclusion. Stable builds follow successful
source runs on `main` in this repository. Dispatch resumes from `main` using
a producer in its history. Resume compares the retained semantic report and
baseline manifest with the current stable release before replay. If the report
lacks the baseline fingerprint or stable has advanced, start a fresh build.
The workflow permits only a descendant
review commit whose changed paths are the exact-explanation file, its count
test, skill manifest, this runbook, and the resume workflow. Existing approvals
must remain byte-equivalent JSON declarations; only exact semantic declarations
may be appended. Producer code and all other data inputs remain unchanged.
The review commit and explanation-file SHA-256 are recorded inside the registry.
The original producer remains the bundle's producer; the supplemental review is
separately attributable. Replay still rejects unmatched, duplicate, or unused
approvals, consumes matched effects once, validates the full bundle, and reruns
the original producer's V2 contract tests before publishing. This is not a
source-health waiver or permission to change retained payload components.

For a `workflow_run` action, GitHub's run-level `head_sha` identifies the
default-branch workflow revision, not necessarily the checked-out source
producer. Recovery verifies the producer against the retained source plan's
`current_producer_commit`, which the original downstream action also checked.
The workflow revision and source producer are recorded separately.

### Selective component release

The scheduled source workflow always refreshes and validates the base snapshot.
It then runs `scripts/tcia_selective_release.py plan` against the immediately
preceding verified release. A fast release is permitted only when both of these
conditions hold:

1. the canonical schema-and-row fingerprint of every snapshot object visible to
   the expensive builders is unchanged; and
2. every producer path changed since the preceding bundle's exact producer
   commit is explicitly classified as unable to affect an expensive component.

DataCite DOI metadata and TCIA EndNote verified-use tables are snapshot-only and
are excluded from the downstream projection fingerprint. `snapshot_meta` is
also excluded because source timestamps do not drive derived content. All other
snapshot schema and data are included. Changes to WordPress, PathDB, clinical,
controlled-access, public non-DICOM, participant, dependency-lock, or non-Markdown
curation inputs therefore select the full build. An unavailable prior release,
unknown code path, missing Git history, malformed plan, unequal fingerprint, or
failed verification also selects or fails into the full path; none may silently
authorize carry-forward.

On an eligible fast release, the source workflow downloads the preceding
clinical and controlled-access artifacts and the downstream workflow downloads
the preceding public non-DICOM, Participant Inventory, and audit artifacts.
Every selected file is checked against both the preceding top manifest and the
captured GitHub Release digest and size. The complete bundle builder then
decompresses each database, verifies its component manifest, SQLite hash,
integrity, profiles, and source health, regenerates the web exports, and builds
a new top-level manifest bound to the triggering producer commit. The result is
still one complete atomic release; it is not a partial snapshot publication.

The run-scoped `tcia_selective_release_plan.json` records the current and prior
projection fingerprints, producer commits, changed paths, disqualifying paths,
mode, and reasons. It is provenance for workflow routing, not a public release
asset. The downstream workflow re-verifies it against the downloaded snapshot,
producer SHA, and preceding release fingerprint before skipping any expensive
step.

Selective reuse never replaces periodic source observation. The single 02:17
America/New_York scheduled run forces the full workflow every day. Manual
dispatches may select the fast path when the projection and producer-path gates
permit it, or set `force_full_build=true`; any explicit clinical refresh input
also forces the full path. This prevents unchanged WordPress/PathDB projections
from carrying independent controlled or clinical sources forward indefinitely.

When a manual run requires a full base build but the clinical dependencies are
unchanged, `plan-clinical` may independently carry the preceding clinical
component forward. It binds the canonical downstream snapshot projection, the
controlled-access component release fingerprint, clinical producer paths, and
the prior component's source health. Reuse is rejected after 26 hours. The daily
scheduled run, `force_full_build`, and every explicit clinical refresh input
force a clinical rebuild, so independent IDC, CDA, fixed external assets, and
same-URL official downloads retain a bounded authoritative observation floor.
The selected gzip is revalidated against both the prior top manifest and GitHub
Release before decompression, and the normal clinical validation and QC export
still run.

After public non-DICOM projection, `plan-participant` independently decides
whether to rebuild Participant Inventory. It hashes visible dataset/download
projections from the snapshot, semantic content from the public non-DICOM
research database, the public audit crosswalk
table, stable controlled-access and clinical release fingerprints, and a
canonical IDC participant projection. Transient build bookkeeping is excluded;
from IDC metadata only the observation timestamp is excluded. Table schema,
participant-facing rows, unmatched-dataset evidence, and other IDC metadata
remain exact dependencies. Reuse additionally
requires the preceding participant database to contain that exact dependency
fingerprint, both prior participant components to have reusable source health,
and no changed participant producer or curation path. Older baselines therefore
rebuild once, and any uncertainty fails closed. The research and audit databases
are release-validated and materialized as one pair, then both pass their normal
validators before semantic comparison continues.

Before starting an expensive local rebuild, exercise both CDA endpoints used by
the clinical builder:

```bash
python3 scripts/tcia_clinical_metadata.py probe-cda
```

This probe uses the same pinned client, exact-ID request shape, and bounded
retry policy as the build. A successful probe permits a normal live build. If
it fails, the clinical builder may reuse the prior CDA rows for stable
promotion only when it can carry forward all three of the following: the last
successful live-observation time, the CDA release fingerprint, and the exact
prior clinical SQLite SHA-256. That evidence is accepted for at most seven
days. Repeated failures carry the original observation time forward rather
than resetting the clock. Missing, malformed, future-dated, or expired
evidence remains degraded and blocks stable promotion.

This bounded exception applies only to `clinical.cda_clinical`, which is a
downstream enrichment source. It does not authorize stale WordPress
publication/visibility/license/download metadata, controlled-access routing,
or another source. The downstream workflow runs `preflight-source-health`
immediately after it verifies and expands the source artifact, before geometry,
public non-DICOM, and Participant Inventory construction.

For local repair work, expensive component outputs may instead be retained as
non-release checkpoints with `scripts/tcia_local_build_cache.py`. A checkpoint
is selected by SHA-256 hashes of every declared file/directory input plus
explicit settings. Stored outputs are hash-verified before atomic restoration.
The utility never uploads or publishes anything.

The public NBIA inventory cache stores Collection observations keyed by API
origin and accession. Reuse requires a valid unchanged hierarchy digest and an
observation less than seven days old. For cached observations, recheck candidate
fallback series against the public NBIA API and current TCIA DOI and license
metadata before adding a route. The pinned IDC comparison runs even when NBIA
observations are reused. Empty checksums force fresh observations.

Use these recommended boundaries:

1. `public-non-dicom`: save the validated public and audit SQLite files, their
   gzip files/manifests, and the geometry refresh report after the complete
   **Build public non-DICOM metadata** block succeeds.
2. `participant-inventory`: save the validated Participant Inventory and audit
   SQLite files plus their gzip files/manifests after that complete block
   succeeds.
3. Never checkpoint away the exact semantic-change explanation gate, correction
   consumption/package step, V2 contract tests, bundle build/validation,
   attestation, or published-release validation. Rerun those gates after every
   restoration.

At minimum, declare `requirements-build.lock`, `scripts/`, `references/`, the
source and baseline manifests, and every SQLite consumed by the stage as
inputs. Conservatively hashing all of `scripts/` and `references/` may cause
extra cache misses, but prevents a relevant code or curation change from being
silently overlooked. Include non-file settings such as the release contract
and PathDB inclusion mode with `--value`.

For example, after a successful public non-DICOM block:

```bash
python3 scripts/tcia_local_build_cache.py save \
  --stage public-non-dicom \
  --input requirements-build.lock --input scripts --input references \
  --input cache/tcia_metadata_v2_staging.sqlite \
  --input cache/public_non_dicom_baseline.sqlite \
  --input cache/public_non_dicom_audit_baseline.sqlite \
  --input cache/public_non_dicom_geometry_seed.sqlite \
  --input dist/tcia_snapshot_manifest.json \
  --value release_contract=streamlined --value include_pathdb_files=true \
  --output cache/public_non_dicom_metadata.sqlite \
  --output cache/public_non_dicom_audit.sqlite \
  --output dist/public_non_dicom_metadata.sqlite.gz \
  --output dist/public_non_dicom_metadata_manifest.json \
  --output dist/public_non_dicom_audit.sqlite.gz \
  --output dist/public_non_dicom_audit_manifest.json \
  --output cache/reports/public_non_dicom_geometry_refresh.json
```

Before repeating that block, run the corresponding `restore` command with the
same `--stage`, `--input`, and `--value` arguments (omit `--output`). Exit status
`0` is a verified hit and `3` is a clean miss; on a miss, rebuild and save the
stage. If any declared source, code, curation, dependency, or setting changes,
the fingerprint changes and the old checkpoint is not selected.

When reproducing the Participant Inventory block locally, defer its cleanup of
`cache/clinical_metadata.sqlite` and `cache/controlled_access_metadata.sqlite`
until after the checkpoint has been saved. Those files are stage inputs and
must remain available while its fingerprint is calculated.

`scripts/tcia_metadata_change_report.py --fail-on-unexplained-high` consumes only
current approved correction effects that exactly match the asset, table,
complete ordered key, change kind, and before/after row SHA-256 values. Partial
matches, duplicate matches, malformed approvals, and unused approvals fail the
stable gate. Active validation waivers are also exact, expiring, and single-use;
expired, revoked, malformed, duplicate, or unused waivers cannot authorize
promotion.

Release reviewers record those one-build approvals in
`references/correction-semantic-explanations-v1.json` using the exact values
from the JSON change report. The workflows bind consumed effects to that
report's SHA-256 and preserve the consumed state across later registry refreshes;
they never reactivate a previously consumed declaration. These one-build gate
approvals are excluded from the durable correction decision-set digest to avoid
self-reference, but remain fully hash-pinned inside the published registry
SQLite/gzip and therefore inside the top bundle fingerprint.

The source plan, source comparison report, and downstream baseline must
identify the same published release. If another build publishes between
stages, restart at the source workflow. Replaying only the downstream job
would reuse the stale registry. Replay checks unused approvals for every
compared artifact even if it recorded zero changes.

The December 27, 2026 registry inherited 2,607 consumed effects as pending
from overlapping December 23 builds. After verified staging and before
importing new declarations, `scripts/tcia_registry_history.py` restores only
that baseline's exact set. It verifies a digest over all ordered effect
columns against the first December 23 release, including the original
consumption report fingerprint. Subsequent releases verify the restored
history without rewriting it. A mismatch requires investigation against
the pinned immutable release. Do not regenerate the digest from a candidate.

Machine-extracted WordPress findings use a stable observation identity derived
from the source record, field, normalized excerpt, detector, and clue class.
Changing an unrelated field in the same WordPress record therefore does not
create another observation or proposal. Exact raw-record hashes and source
update times remain preserved in `correction_observation_versions`; this
separates finding identity from version provenance without discarding evidence.
Change reports canonicalize JSON values before comparison and record the exact
prior bundle fingerprint, so serialization order and overlapping pipeline runs
cannot be mistaken for new metadata changes.

The source workflow samples the public WordPress, PathDB, and EndNote endpoints
on the build runner before snapshot acquisition. When a verified prior snapshot
is available, it also samples one previously published IDC-routed DICOM manifest.
Probes run concurrently, read up to 4 KiB each, and retry transient network
and HTTP failures after 15, 45 and 90 seconds. Persistent outages or unexpected
responses from fixed endpoints stop the job before the snapshot build. A missing,
retired or malformed prior manifest sample alone does not block current discovery.
The full build still requires exact IDC scope resolution. The diagnostics artifact
includes source labels, statuses and attempt counts in `tcia_source_preflight.json`.
Snapshot acquisition also uses longer retry delays (10, 20 and 30 seconds).

When that gate fails, the source workflow uploads a non-release, run-specific
`tcia-metadata-v2-diagnostics-<run-id>-<run-attempt>` Actions artifact under
`always()`, retained for 30 days. It contains the diagnostics-only status
sentinel, the source preflight results, the complete hash-based JSON/Markdown
change report when reporting was
reached, the registry validation summary, and, when present, the
initial-registry bootstrap evidence. It deliberately excludes raw SQLite/gzip
payloads, component manifests, dependency lock inventories, credentials, and
the validated source-artifact name. Access follows the repository's Actions
artifact permissions; GitHub does not provide a separate private flag for an
artifact in a public repository. The normal source artifact and downstream
release remain blocked. Reviewers must use the JSON record's exact artifact,
table, complete ordered primary key, change kind, and before/after digests.

The same workflow also writes `release_review_queue.json` and
`release_review_queue.csv`. These files group otherwise-unexplained public
non-DICOM and Participant Inventory changes only when every row resolves to one
exact `(dataset_type, short_title)` scope. Clinical, correction-registry,
cross-dataset, ambiguous, and unresolvable changes remain in the blocking list.
Queue membership is not an approval and does not alter a release candidate.
Each entry carries an exact change count and digest so a maintainer can review,
approve, or explicitly hold back one dataset without granting a blanket waiver.

A future dataset holdback must restore the complete verified prior dataset
scope before artifact packaging, regenerate all dependent Participant Inventory
rows and manifests, and rerun the ordinary semantic gate. Never publish the
changed rows while merely labeling them queued, and never auto-hold an
ambiguous or cross-dataset change.

The one-time correction-registry migration is permitted only when the immediately
prior published bundle is a digest-verified schema-2 release that has no
correction asset, component, decision-set summary, or profile selection. The
source workflow records a critical passed `initial_registry_bootstrap`
validation plus hash-bound evidence containing the prior bundle fingerprint and
the complete initial decision-set digest. Its authorization scope explicitly
excludes metadata-row changes and all future missing/corrupt registry cases;
once a release link or bootstrap record exists, the bootstrap command refuses
to run again.

The reviewed HCC-TACE-Seg identifier migration is represented as one decision
containing 105 exact old-to-new aliases and 210 independently matched removal
and addition effects. The change report may pair equal-count key substitutions
when every semantic non-key value is identical. One-to-one fact-ID migrations
from CDA, Collection inheritance, WordPress dataset inference, or an official
TCIA clinical download are nonblocking because only opaque row/fact identity
changed. A changed concept, subject, value, source, or other semantic payload
still fails closed. Other source kinds remain gated, including the reviewed
HCC-TACE-Seg migration; each of those exact effects must still match and be
consumed once.

Linking the immediately preceding published release into the correction
registry is also nonblocking only when the change report proves one append-only
link for its exact baseline fingerprint: the release tag must end in that
fingerprint prefix, source health must be `verified_current`, the linked
revision set must exactly equal the prior registry's active non-semantic
decision set and digest, and the evidence-health view must report zero stale
revisions. Modified, removed, degraded, unverified, mismatched, or unrelated
release-history rows remain blocking.

The predecessor's `change_report_sha256` is optional, matching `link-release`
and the scheduled source producer. An absent hash does not bypass the baseline
fingerprint, exact decision-set membership/digest, tag, or health checks. A
supplied hash must be a valid SHA-256 value. Published historical bundles do
not necessarily include a semantic report asset; do not invent a report hash.

This release intentionally changes 105 previously published
`clinical_facts.fact_id` values. Those hashes are derived, opaque row identities,
not a stable public identifier contract. The complete evidence-bound old-to-new
mapping is published only in the `audit_support` correction registry decision;
`research_detail` remains unchanged and does not include it. Consumers that
persisted these fact IDs must install `audit_support` for this release and apply
that exact mapping. MCP and REST do not promise an alias lookup for fact IDs.

## DICOM source relationships during viewer-link migration

Analysis Result clinical inheritance resolves each public TCIA-hosted `.tcia`
download manifest against the pinned IDC series index. Both NBIA search links
and IDC dataset-filter/shared-cart links use the same manifest selection;
viewer URL strings and cart names do not establish patient identity. The
crosswalk records the WordPress download ID, original manifest SHA-256,
canonical series-set SHA-256, IDC data/package version, source Collection, and
the patients belonging to that Collection's selected series. Source Collections
must map uniquely to visible WordPress Collection identities. Inheritance is
restricted to each source's resolved patients, including multi-Collection
downloads; bare PatientIDs never authorize a join across Collections. If the
pinned IDC index lacks a migrated download's series, the resolver requests
public TCIA NBIA metadata for those exact UIDs in bounded batches. Its mapping
hash binds only UID, Collection, and PatientID; raw NBIA response hashes are
retained in component audit metadata. This records index lag without claiming
that the series are currently available through IDC. Conflicting IDC mappings
cannot be overwritten by this fallback.

An incomplete, ambiguous, unavailable, or unsupported manifest for an
IDC-routed DICOM download blocks the source build. A target PatientID that
would collapse multiple source-Collection namespaces also blocks the build.
`dicom_source_scope_diagnostics.json` records affected download IDs and coverage
without patient identifiers or source URLs, and is uploaded on workflow
failure. Legacy NBIA downloads lacking complete series metadata coverage retain their
existing explicit WordPress relationship path and appear in these diagnostics;
they do not acquire a partial manifest-derived relationship. Successful scope
diagnostics are included in the clinical component metadata. Clinical source
signatures bind the new manifest-backed relationship evidence, so a changed
manifest rebuilds inherited facts even when a shared-cart URL is unchanged.
Offline clinical builds cannot silently bypass unresolved IDC-routed downloads.

The selective planner also forces a full rebuild when visible Analysis Result
DICOM manifests exist. An unchanged WordPress URL does not prove unchanged
external manifest bytes. Fast carry-forward stays disabled for these snapshots
until the planner can verify the external content hashes before routing. Forced
full plans retain the verified prior release fingerprint and producer commit.

Changing provenance or cohort coverage still runs through the ordinary exact
semantic gate. A passing fixture test does not authorize changed release rows;
review the fresh candidate and its source evidence before publication.

The October 21 migration was independently replayed against immutable bundle
`2eadf2ef8fb38e61fa967adcf042c7eb4395a75a3e5b1df4dbdc4a995be13c1f`.
Source run `39655839796` reported exactly the reproduced 14,081 added clinical
facts, 2,809 provenance-only fact updates, and 3,546 added clinical subjects.
There were no existing fact-value changes or fact/subject removals. Three
additional policy revision/effect pairs record only the changed clinical module
fingerprint; all three derivation function ASTs match the prior producer.
The four exact explanation batches bind the full changed-row digests and counts
to that source report; they do not grant a standing manifest or source-health
waiver. The source report SHA-256 is
`892d4ab6db6fe4cbee282ec8b6019956ccad6cee32fd07d316600940c057747e`.

## Supporting Utilities

- `scripts/tcia_freshness.py`: compare operational files with the published skill manifest.
- `scripts/tcia_metadata_change_report.py`: compare rebuilt artifacts and produce review summaries.
- `scripts/tcia_manifest_series_uids.py`: extract Series Instance UIDs from legacy manifests.
- `scripts/tcia_create_data_retriever_csv.py`: create supported route-column manifests.
- `scripts/datacite_tcia_dois.py` and `scripts/tcia_publications.py`: DOI and verified-publication maintenance/query utilities.

See `references/snapshots.md`, `references/schema.md`, and `references/artifact-model.md` for the detailed release and database contracts.

## Versioned Identifier Policy

Treat identifiers such as `/v2/`, `scripts/tcia_v2_bundle.py`, `TCIA_V2_*`,
`tcia_metadata_v2_bundle_manifest.json`, and `tcia-metadata-v2-latest` as
compatibility contracts. Preserve them in commands, endpoints, configuration,
release assets, and migration notes. In general public prose, describe the
REST service, release bundle, installer, and artifacts without embedding a
version number unless the version distinction is material to the task.


### November 2 compact schema candidate review

Retained candidate run `41490652317`, produced by `d2e16afe42d7935ddb0c3b73a0610f1e66c09687`
against baseline `35e58c4b193c51a593e2a688f9793a27af2ca0c68c4cd8f8600535ec2a20e11b`, passed assembly and artifact
checks but stopped at the exact semantic gate. Independent complete row review
verified all 201,290 reported changes against the actual hash-verified SQLite files.

The 171,502 image-metadata report differences project existing canonical asset
titles instead of two retained metadata aliases: 171,374 Bone-Marrow-Cytomorphology
rows and 128 CPTAC-non-CCRCC rows. All stored metadata columns, reconstructed JSON,
and provenance are otherwise identical. The 29,788 participant-asset rows change
only `source_version` from `schema-v8` to `schema-v9`; their identities, counts,
bytes, access, geometry and routes are identical. No mapping or data correction is
authorized by this review. Both exact full-table change-set digests and every
reported before/after row hash were verified; two finite declarations cover only
these transitions. The original producer and candidate payloads remain unchanged.

Complete independent review receipt SHA-256:
`0fc837559c95f9372bfd80e8992d43af75ecdde4398ed3585749dd1b99366cd3`. Retained report SHA-256:
`a83fd1e5265754f0ef09bbb1271a401c5c024b1d335510439d6e72d5c8fe29eb`. Resume this retained candidate through the
existing append-only semantic-review contract, then require normal bundle,
component, provenance and publication validation.
