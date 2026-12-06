# TCIA Query REST and MCP Client Reference

The read-only REST API and MCP tools share a query service backed by TCIA's
published metadata snapshots. Participant download planning can also look up
public DICOM series metadata in IDC. The service handles metadata only.

## Connect to REST or MCP

| Interface | Hosted demo | Path on your server |
| --- | --- | --- |
| REST interactive docs | [Swagger UI](https://tcia.duckdns.org/v2/docs) | `/v2/docs` |
| REST machine-readable schema | [OpenAPI](https://tcia.duckdns.org/v2/openapi.json) | `/v2/openapi.json` |
| MCP streamable HTTP | [MCP endpoint](https://tcia.duckdns.org/mcp) | `/mcp` |

Use `/v2/` for new REST integrations. Configure the MCP endpoint in an
MCP-capable client using streamable HTTP. Local MCP clients can also use stdio.

The same MCP endpoint supports both protocol versions:

- `2026-07-28` uses stateless requests and `server/discover`.
- `2025-11-25` and earlier supported revisions use the compatibility handshake.

Let clients negotiate the protocol version automatically.

For self-hosting, including local smoke tests, see the
[REST and MCP deployment guide](./DEPLOYMENT.md).

## Tool Surface

Core MCP tools:

- `get_snapshot_info`
- `search_datasets`
- `get_dataset`
- `search_datacite_dois`
- `get_datacite_doi`
- `search_verified_publications`
- `get_dataset_impact`
- `get_dataset_versions`
- `get_dataset_v1_releases`
- `get_current_downloads`
- `get_download_plan`
- `get_participant_download_plan` — shared public DICOM/non-DICOM image selection
- `summarize_access`
- `find_dicom_annotations`
- `get_participant_summary` — curated archive or selected-dataset totals and species breakdown (Participant Inventory schema 10+)
- `search_participants`
- `get_participant`
- `get_participant_assets`
- `get_dataset_participant_coverage`
- `find_participant_link_issues`
- `resolve_file_dois` — resolve supplied file locators to DOI records without fetching them

Optional detail tools:

- `find_public_non_dicom_assets`
- `find_controlled_access_datasets`
- `get_controlled_access_files`
- `find_clinical_datasets`
- `get_clinical_subjects`
- `get_clinical_facts`
- `get_clinical_conflicts`

The default public MCP surface contains these 28 supported tools. NIfTI,
pathology, and other public non-DICOM discovery uses
`find_public_non_dicom_assets`. Set `requires_annotations=true` to select
non-DICOM `segmentation`, `annotation`, and `annotation_snapshot` roles. This
discovers annotation-like assets but does not infer source-image relationships.

Participant discovery and asset drill-down expose WordPress-aligned
`data_categories`, `data_types`, and `file_formats`, with access kept as an
independent facet. They also expose `geometry_statuses` and geometry assessment
counts. The older `modalities` and `data_domains` parameters remain additive
compatibility filters; `media_kinds` and `object_roles` remain technical detail
filters for public non-DICOM assets rather than the primary user-facing model.
Use `modalities` and `geometry_statuses` on `find_public_non_dicom_assets` for
file-grain geometry review.

The REST routes cover dataset and
release history, participants, public non-DICOM detail, controlled-access public
metadata, clinical detail, DataCite DOI metadata/citations, verified analytical
publications, dataset impact, and TCIA DICOM annotation-download signals. Public
DICOM series relationships remain an IDC/idc-index concern. Retired specialized
NIfTI and pathology tools are not available on the MCP surface. Their retired
standalone REST paths remain under `/v1/` only as stable `410 Gone` migration
responses; use `/v2/public-non-dicom/assets`.

## Combined participant criteria

`search_participants` and `POST /v2/participants/search` accept `diagnosis`,
`primary_site`, and `include_inferred` alongside imaging filters:

```json
{"short_titles":["CMB-LCA","NSCLC-Radiomics"],"modalities":["CT"],"diagnosis":"Carcinoma","primary_site":"Lung","include_inferred":true,"limit":25}
```

Criteria combine with AND before paging. Text is a literal case-insensitive
substring (1–200 nonblank characters), without synonym expansion. Disease site
is distinct from scan anatomy. Clinical filtering supports Collections; `both`
returns Collections and an explicit Analysis Result request is invalid.
`include_inferred=false` requires patient-level source evidence and a false
inference flag for every selected clinical field; alone, it requests any
patient-level clinical evidence. The default allows supported inferred labels.

`clinical_query` echoes the criteria, matching mode, Collection scope and snapshot.
Each `clinical_match` includes labels, separate inference flags, diagnosis/site
evidence scopes and whether any patient-level clinical evidence exists.
Missing clinical metadata returns 503. Cursors bind all three source components.
Unknown REST search fields are rejected. See [clinical guidance](../references/clinical.md).

## Controlled-file transfer sizes

Server 0.7.1 separates reported inventory sizes from exact archive payload sizes
on MCP `get_controlled_access_files` and REST controlled-file responses:

- `file_size_bytes` preserves the reported inventory value; `file_size_basis`
  identifies `series_metadata`, `manifest_exact`, `manifest_rounded`, or `unknown`.
- `download_size_bytes` is populated only from an explicit integer byte count in
  the file's matching manifest row. A rounded label such as `24.39 MB` is never
  an exact transfer-size assertion.
- `download_size_label` retains the short manifest size label for display.
- `checksum` and `checksum_algorithm` retain available payload-manifest hashes.

DICOM series metadata can describe uncompressed content, whereas the authorized
file is a compressed ZIP. Clients must not use that series size to validate the
ZIP byte count. Unknown exact sizes remain null; transfer engines still validate
response Content-Length and supplied checksums. No credentials or signed URLs
are obtained by this projection.

## Public Contract

- `search_datasets` is intentionally compact. Use `get_dataset` for narrative
  and complete download/access detail.
- High-volume dataset, participant, download, participant-asset, and public
  non-DICOM searches return `has_more`, `truncated`, and an opaque
  `next_cursor`. Reuse the same filters and limit with that cursor. Cursors are
  bound to the installed release/component and actual file generation, and are
  rejected after an install or in-place artifact change.
- Public response schemas are closed: undeclared fields and incorrect types are
  rejected, with variable provenance confined to named typed metadata objects.
- Invalid limits/cursors are errors; limits are never silently clamped.
- MCP tools advertise structured output and read-only, non-destructive,
  idempotent metadata. All tools except participant download planning are
  snapshot-local; the planner advertises external metadata access explicitly.
- REST errors use RFC 9457-style `application/problem+json` documents with
  stable `code` and `retryable` fields.
- `/v2/live` reports process liveness. `/v2/ready` validates the install
  manifest/receipt, component schemas and query surfaces, and visible dataset
  coherence; unchanged results are cached. `/v2/health` remains an undocumented alias.
- The current OpenAPI document omits every V1 route. Supported V1 URLs remain
  breaking deprecated aliases; retired NIfTI/pathology URLs return `410 Gone`.
  All return `Deprecation`, `Sunset`, and migration `Link` headers.

See [API upgrade notes](../references/api-upgrade-notes.md) for intentional
client-visible changes.

MCP resources:

- `tcia://guide`
- `tcia://snapshot/info`

## Curated participant counts

Call `get_participant_summary` or `POST /v2/participants/summary` with optional
`short_titles` and `dataset_type` (`both`, `Collection`, or `Analysis Result`).
The response contains `participant_count`, category totals (including
`human_participant_count`), `species_breakdown`, selected/inventoried dataset
counts, a release fingerprint, and any inventory coverage notices. It contains
no identity issue ledger. Omit titles for archive totals; an empty selection or
unknown title is rejected. The selected total counts each curated group once.

`get_snapshot_info.v2_capabilities.participant_summary` advertises schema-10+
summary availability from the installed manifest. Older inventories retain their
existing discovery APIs but cannot supply this summary. Staff can use
`find_participant_link_issues` for source status plus `current_disposition`;
see [identity methods](../references/participant-identity-methods.md).

## Shared download plans

`get_download_plan(short_title, dataset_type=None, download_ids=None, access_levels=None)`
and `GET /v2/datasets/{short_title}/download-plan` share one read-only implementation.
The complete selected metadata inventory is returned with `plan_version`, `scope`,
`downloads`, and one `software` help dictionary. The three per-download codes are
`software_requirement`, `requirement_status`, and `download_method`; `requirements_url`
is now included in ordinary download responses. See
[the compact contract](../references/download-requirements.md).

Use `dataset_type` to disambiguate shared Collection/Analysis Result short titles.
Unknown requested IDs fail; explicit access filters define a subset and its counts.
`open` includes open/noncommercial downloads while retaining license conditions.
No payloads, local manifests, keys, or signed URLs are handled by this service.
Collection search also returns `data_categories` directly. The schema-9 builder
persists the compact codes and four shared software definitions; earlier snapshots
use the same resolver for compatibility.


Public non-DICOM whole-slide file responses now carry explicit `imageUrl` and
`download_file_name` fields for recognized public PathDB file routes, alongside
representation/access-basis codes. Raw source URLs remain unchanged. See
`references/download-requirements.md` for the source/access/format restrictions.

## Participant image planning

`POST /v2/participants/download-plan` and MCP `get_participant_download_plan` accept
1–100 TCIA participant keys, one modality, and `file_format` (`DICOM` or `non-DICOM`).
The service validates visible dataset-scoped identities rather than accepting bare
patient identifiers. It returns rows, per-participant coverage (including zero
matches), unresolved reasons, provider versions, and metadata snapshot identity.
This first contract selects public data only; existing controlled-file inventory
and authorized TDR download workflows remain separate.

DICOM selection uses the official IDC REST service with bound SQL parameters over
verified dataset DOIs, IDC participant identifiers and available collection mapping.
Requests are bounded to 45 seconds per provider selection and 10,000 selected items;
results are paged and versions checked before/after. A small process-local metadata
cache expires after 60 seconds and is keyed by provider version and exact selection.
An unavailable/truncated provider, changed data generation or invalid scope is an
explicit error, never a zero-match response. Split selections that exceed limits.
Breast-Diagnosis image plans use the exact current TCIA manifest series recorded
in the bundle. The build uses NBIA metadata until IDC contains the full current
UID set. The hosted dataset download plan keeps the TCIA manifest and suppresses
the IDC search link while NBIA supplies the current edition. DICOM-SR-Breast-Clinical
retains its separate SR inventory and IDC route.

Non-DICOM selection reuses the released TCIA public-file routes and identity
namespaces. Unsupported routes remain unresolved and block SDK transfers.

The API does not accept credentials, proxy images, expose arbitrary upstream SQL,
or infer image/segmentation relationships. `tcia_utils` sends the selected UIDs or
file routes to the independently installed TDR engine for actual transfers.


## Exact file-locator DOI resolution (server 0.8.0)

`POST /v2/files/resolve-dois` and MCP `resolve_file_dois` share a read-only,
snapshot-local resolver. Submit 1–200 locators with unique request IDs:

```json
{"locators":[{"id":"one","kind":"drs_uri","value":"drs://nci-crdc.datacommons.io/dg.4DFC/EXAMPLE"},{"id":"two","kind":"image_url","value":"https://pathdb.cancerimagingarchive.net/system/files/wsi/example.tif"}]}
```

Kinds are `drs_uri`, `file_id`, `series_instance_uid` (controlled inventory), and
`image_url` (public PathDB files). Public DICOM UID discovery remains with IDC/NBIA.
The resolver never opens a supplied locator or authenticates to a repository.
Credential-bearing URLs and query/fragment-bearing URLs are rejected without
including their values in error details. Do not submit signed download URLs.

Each result echoes the input ID/kind/value and returns `matched`, `unmatched`,
`ambiguous`, or `unavailable`, plus dataset matches and their DOI/provenance.
One unique visible dataset identity is required for `matched`; ambiguous matches
are never assigned automatically. Up to 20 matches are returned per locator,
with `truncated=true` for larger ambiguity sets. Hidden and absent publication
identities are excluded. HTTP/HTTPS forms of stored PathDB URLs are equivalent;
paths and file IDs are otherwise exact. Filenames alone are not matched.

The response includes the installed release fingerprint and bundle generation
time. Missing components/indexes produce per-locator `unavailable` results,
allowing other kinds in a mixed batch to succeed. Malformed requests return
422 Problem Details. Changing database generations during a query returns 503.

URL and file-ID lookups require server 0.8.0 or later and the corresponding
indexes in the `research_detail` bundle. Older artifacts can still support
DRS and series lookups.
