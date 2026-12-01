# API Upgrade Notes

## Dataset filters and access summaries

Catalog labels match whole values, ignoring case and surrounding spaces. The
free-text `query` still supports partial search. Related Analysis Results match
whole Collection short titles in the source-collection field.

Use `collection` or `analysis_result` wherever a tool or route takes
`dataset_type`. Search and aggregate operations also accept `both`. Legacy
spellings such as `Analysis Result` and `analysis-results` remain valid. Invalid
types return an invalid-request error.

For a short title shared by a Collection and an Analysis Result, pass
`dataset_type` to `summarize_access` or
`GET /v2/datasets/{short_title}/access`. The response groups only the selected
record's downloads. Restart pagination for dataset and download searches when
switching to the exact-match implementation.

## MCP Python SDK 2 And Protocol 2026-07-28

The MCP adapter now uses MCP Python SDK 2.x. One Streamable HTTP endpoint serves
the current `2026-07-28` stateless protocol and the earlier handshake-era
revisions, so existing clients continue to connect while newer clients can use
`server/discover`.

This protocol revision is independent of the TCIA V2 metadata bundle version and
release fingerprint. MCP negotiation describes how a client talks to the server;
`get_snapshot_info` describes which TCIA metadata generation the server queries.

## Server 0.5.1: consistent multi-value fields

Dataset search, detail, related-result and access-summary categorical attributes
always return JSON arrays of strings, including singleton and empty values.
This covers categories, download data/file types, external-resource labels,
cancer types/locations, species, source collections, licenses, and programs.
Download rows keep data/file/category/resource fields as arrays too. Source
semicolon aggregates are parsed at the response boundary; embedded commas in a
label remain intact. IDs, URLs, names, access labels, and prose remain scalars.
The underlying snapshot source values are unchanged. This is one coordinated
REST/MCP contract update, with no legacy-server compatibility layer in the SDK.

## Server 0.4.0

This release adds citation and research-impact discovery to the immutable public snapshot.

- `search_datacite_dois` and `get_datacite_doi` expose basic DataCite metadata, creators, source-specific event metrics, and APA, Vancouver, Chicago author-date, BibTeX, or RIS citation output.
- `search_verified_publications` exposes TCIA's EndNote-backed records of verified analytical use. A linked TCIA dataset was analyzed in the listed publication; this is stronger than a mention or bibliographic citation.
- `get_dataset_impact` combines those signals while preserving their separate provenance. DataCite counts are not TCIA download totals.
- REST equivalents are `/v2/datacite/dois`, `/v2/datacite/dois/{doi}`, `/v2/publications/verified-use`, and `/v2/datasets/{short_title}/impact`.
- The base snapshot schema is version 8 and now requires `agent_datacite_dois`, `agent_tcia_publications`, and `agent_dataset_impact`.

## Server 0.3.0

This release intentionally narrows and types the public agent/API contract.

- Public MCP and REST inputs no longer expose legacy internal-source query
  switches. Raw-source inspection remains a maintainer-only local CLI concern.
- `search_datasets` returns compact summaries. Call `get_dataset` for narrative fields, complete access/license detail, current downloads, and related Analysis Results.
- High-volume dataset, participant, download, participant-asset, public non-DICOM, and V1-release searches return `has_more`, `truncated`, and `next_cursor`. Pass `next_cursor` back with the same filters and limit. Cursors are opaque and bound to the query, declared release/component identity, and actual installed-file generation; restart pagination after any install or in-place artifact change. V1-release discovery is newest-first.
- Limits outside each operation's documented range are rejected instead of silently defaulted or clamped.
- REST failures use `application/problem+json`: 404 for missing entities, 422 for invalid input/cursors, 503 for unavailable snapshot artifacts, and 500 for unexpected failures. MCP errors include the same stable code and a corrective action.
- MCP tools advertise structured output plus read-only, non-destructive, idempotent, snapshot-local metadata.
- Public response models reject undeclared fields and incorrect types. Variable provenance and manifest metadata is confined to explicitly named typed objects.
- The V2 OpenAPI document contains only V2 routes. Explicit `/v1/...` URLs are **breaking deprecated aliases**, not wire-compatible V1 implementations: they use V2 compact fields, cursor envelopes, strict limits, and Problem Details errors. Every `/v1` response carries `Deprecation: @1798675199`, `Sunset: Fri, 31 Dec 2027 23:59:59 GMT`, and `Link` headers to the V2 docs and this migration note.
- `/v2/live` is process liveness. `/v2/ready` validates the manifest/install receipt fingerprint, installed profile/assets/components, component schema metadata, required query surfaces, and visible WordPress dataset coherence, caching the result until an installed file changes. The baseline accepts bundle manifest schemas 2 and 3; schema-3-specific operational fields may add stricter checks during integration. The old `/v2/health` URL remains as an undocumented compatibility alias.
- Public bundle/snapshot DTOs no longer disclose filesystem paths.
- Retired standalone NIfTI/pathology MCP tools have no environment-variable opt-in. Use the unified V2 public non-DICOM and participant tools.
- Retired standalone `/v1/nifti/...` and `/v1/pathology/...` REST URLs return stable `410 Gone` Problem Details plus the standard V1 deprecation/migration headers; they never query legacy sidecars. Use `/v2/public-non-dicom/assets`.

Clients should treat additive response fields as compatible, avoid decoding cursors, and use the advertised OpenAPI/MCP schemas rather than hand-maintained field lists.

## Participant Inventory schema 10

Additive `get_participant_summary` MCP tool and `POST /v2/participants/summary`
REST endpoint use release-built curated groups for archive and selected-dataset
counts. No runtime graph reconstruction or raw-row fallback is performed. Install
a rebuilt schema-10 bundle before using this capability; existing bundles remain
compatible with existing tools. Staff issue responses add optional
`current_disposition` and `disposition_evidence_reference` fields while retaining
raw status/filter semantics. See `participant-identity-methods.md`.

## Shared download-plan addition

The unpublished shared-plan revision adds MCP `get_download_plan` and REST
`GET /v2/datasets/{short_title}/download-plan`, plus collection-search
`data_categories` and download `requirements_url`/compact routing codes.
These are additive fields and a read-only operation. Clients should consume the
shared plan rather than copy its interpretation rules. An SDK that needs the new
endpoint reports its absence explicitly; it does not silently infer a substitute.
This change does not deploy a server or publish a metadata/PyPI release.

The unpublished participant-image examples also require the explicit public slide
file descriptor fields in `Asset`: `imageUrl`, `download_file_name`,
`download_representation`, and `download_access_basis`. These are derived by the
read-only service for recognized public file records, preserve source URLs, and
need a service code update. No new query route, payload proxy, or additional
artifact-schema change is introduced by these descriptors.

## Compact artifact storage upgrade

Controlled-access component schema 3 and public non-DICOM component schema 9
preserve the REST/MCP field contracts. Upgrade the skill producer/installer and
Participant Explorer before selecting these component versions. Explorer accepts
both preceding and new component versions and reads public assets through the
agent views. No REST route or MCP tool rename is required. Direct SQL consumers
must use `agent_public_non_dicom_assets` for source URLs and
`agent_public_non_dicom_image_metadata` for reconstructed metadata; physical
storage columns and JSON key order are not a presentation contract.

A schema upgrade requires a full source/downstream build, not selective reuse of
old detail components. Updating repository code or publishing a release does not
update running services: install the validated new bundle and restart each
service separately, then verify the installed release fingerprint.


## Server 0.8.0: exact file-locator DOI resolver

REST `POST /v2/files/resolve-dois` and MCP `resolve_file_dois` accept up to 200
public metadata locators and return exact dataset DOI matches. Preserve
`matched`/`unmatched`/`ambiguous`/`unavailable` status and the release fingerprint;
do not pick a DOI from an ambiguity set. See the server README for request and
response semantics. This adds indexes to the existing controlled and public
non-DICOM SQLite artifacts, with no new artifact/profile or schema-column change.
Old artifacts remain usable by existing endpoints; resolver kinds requiring a
missing new index report unavailable until rebuilt artifacts are installed.
