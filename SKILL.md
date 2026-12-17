---
name: tcia-query-skill
description: Find and verify datasets and research using The Cancer Imaging Archive (TCIA). Use for TCIA Collections and Analysis Results, participant or annotation availability, dataset DOIs and citations, publications that analyzed TCIA data, licenses, viewers, and official download routes.
license: Apache-2.0
---

# TCIA Query Skill

Use the canonical TCIA Collection or Analysis Result page to establish whether TCIA publishes a dataset and to verify its description, reported counts, license, and downloads. The hosted services query a published metadata snapshot. IDC, DataCite, and other downstream sources can add detail or provide access routes. Aggregated participant counts and harmonized clinical values are derived curation. For authoritative participant-level values, consult the original supporting files linked from TCIA. Report discrepancies explicitly.

## Choose a query route

- **MCP.** Connect to [https://tcia.duckdns.org/mcp](https://tcia.duckdns.org/mcp) using Streamable HTTP, or use an already configured TCIA MCP connection. Start with `get_snapshot_info` for bundle and capability information, then use compact search and follow up on relevant datasets.
- **REST.** The base URL is `https://tcia.duckdns.org/v2`. Use the [interactive docs](https://tcia.duckdns.org/v2/docs) or [OpenAPI schema](https://tcia.duckdns.org/v2/openapi.json). Send a POST request to `https://tcia.duckdns.org/v2/datasets/search` with a JSON body such as `{"query":"prostate","modalities":["MR"],"limit":5}`. Follow up with `GET /v2/datasets/{short_title}`.
- **Browser only.** Use the public TCIA catalog below for routine queries when the client can only browse or when MCP and REST are blocked. A GET-only browser can fetch REST detail for a known short title, but dataset search requires POST. Say when you switch from the hosted snapshot to public pages.
- **Local artifacts.** Use a local bundle for explicitly requested offline, bulk, custom SQL, or pinned-release work. Skip installs and payload downloads for routine questions.

### Browser-only fallback

Start with the [TCIA Dataset Explorer](https://www.cancerimagingarchive.net/dataset-explorer/) to search Collections and Analysis Results. If the Explorer is unavailable or the browser cannot interact with it, search `site:cancerimagingarchive.net` by title, short title, or DOI. Open the canonical `/collection/` or `/analysis-result/` page and check its Data Access, license, citation, and version information. Check related Analysis Results for annotations, segmentations, and labels. Cite the canonical page and dataset DOI. State which claims remain unverified if a page, download table, or supporting file cannot be checked. Report page-level findings at that scope when archive-wide or participant-level coverage is unavailable.

## Check metadata freshness

1. For hosted metadata, read `v2_bundle.release_fingerprint` and `v2_bundle.generated_at_utc` from MCP `get_snapshot_info` or REST [GET /v2/bundle](https://tcia.duckdns.org/v2/bundle). REST [GET /v2/ready](https://tcia.duckdns.org/v2/ready) checks readiness. For a local bundle, read the installed manifest. When freshness matters, identify the source and report the fingerprint and bundle timestamp if available.
2. If the user needs the **latest published metadata**, fetch only the [stable release manifest](https://github.com/kirbyju/tcia-query-skill/releases/download/tcia-metadata-v2-latest/tcia_metadata_v2_bundle_manifest.json). Compare its top-level `release_fingerprint` to the deployed or installed fingerprint. A match verifies the same release. If they differ, give both dates and explain whether the hosted or local release is behind. If comparison fails, state that latest-published status is unverified and retain any known fingerprint and timestamp. When the user asks to use the installed bundle, answer from that release. For current dataset facts, verify them on the canonical TCIA page and identify that evidence.
3. A bundle timestamp dates the metadata release. Use dataset history for first release and last update, and state coverage limits before drawing conclusions from a missing result. For browser-only answers, report what you verified on the pages and when you checked them.

Checking the skill instructions is separate. If asked to verify them, or before choosing and installing a local bundle, run `python3 scripts/tcia_freshness.py check` when a full install and the helper are available. It checks skill files against the version manifest and leaves metadata artifacts alone. If unavailable, report that limitation only when skill freshness is relevant.

## Query and answer

Append the REST paths below to the base URL above.

| Need | MCP tool | REST path |
| --- | --- | --- |
| Find or inspect datasets | `search_datasets`, `get_dataset` | `POST /datasets/search`, `GET /datasets/{short_title}` |
| Check access and download requirements | `summarize_access`, `get_download_plan` | `GET /datasets/{short_title}/access`, `GET /datasets/{short_title}/download-plan` |
| Count or find participants | `get_participant_summary`, `search_participants` | `POST /participants/summary`, `POST /participants/search` |
| Verify analytical use or format a dataset citation | `search_verified_publications`, `get_datacite_doi` | `GET /publications/verified-use`, `GET /datacite/dois/{doi}` |

- Use visible TCIA records for discovery. Check related Analysis Results before concluding a Collection lacks annotations. For a shared short title, specify `collection` or `analysis_result` in single-dataset tools that accept `dataset_type`. Follow `next_cursor` with the same filters and limit while `has_more` is true.
- Use the curated participant summary and its coverage notices. Use `human_participant_count` when asked about people. Keep participant identities scoped to the dataset and record type. Include every in-scope format and access level for inventories. Use `get_participant_assets` for detail and `get_dataset_participant_coverage` for completeness questions. Check original tables and ingestion or linkage coverage before interpreting blanks. Preserve recorded and inferred values with field-level provenance. Clinical participant search filters apply to Collections.
- The [TCIA EndNote XML export](https://cancerimagingarchive.net/endnote/Pubs_basedon_TCIA.xml) is the source for publications that verifiably analyzed TCIA data. Use [DataCite](https://commons.datacite.org/) for dataset DOI metadata and citation. Report source-specific metrics only for what they measure. For exact file locators, use `resolve_file_dois` or the REST path `POST /files/resolve-dois` when supported. Preserve unmatched, ambiguous, or unavailable status. Never fetch supplied locator URLs or guess from filenames.
- Cite the TCIA page and DOI where available. For discovery, give the record type, match reason, license, access route, and caveats. Label derived results as curated metadata and link original supporting files where relevant. Report the evidence and its limits without making medical, legal, or dataset suitability determinations.

## Access and downloads

- Use dataset and download licenses to distinguish open, open noncommercial, mixed, and controlled access. Consult the [NIH Controlled Data Access Policy](https://www.cancerimagingarchive.net/nih-controlled-data-access-policy/). A public page or manifest gives no authorization for controlled files. Never construct public download or viewer links for controlled data.
- For public DICOM detail and viewer links, use [NCI Imaging Data Commons](https://portal.imaging.datacommons.cancer.gov/) after verifying TCIA provenance. Request viewer links from IDC. Use NBIA v4 for series missing from IDC or when explicitly requested. For public non-DICOM detail, use the TCIA dataset page and available TCIA inventory. Use published PathDB or Aspera routes as provided. For command-line transfers of a published Aspera Faspex package, see the [TCIA Aspera CLI notebook](https://github.com/kirbyju/TCIA_Notebooks/blob/main/TCIA_Aspera_CLI_Downloads.ipynb). PathDB viewing copies may differ from submitter-provided Aspera packages.
- For a file inventory from a published Faspex 5 public link, use the [public-link OAuth listing procedure](references/aspera.md#browse-package). Listing paths and sizes does not require an image transfer.
- For manifest-backed public DICOM, use the current TCIA manifest and the verified
  provider for each series. IDC viewer links require IDC verification. A collection
  name or DOI alone does not establish series or release coverage.
- Ask whether the user wants a portable manifest or a direct transfer before moving files. Use [TCIA Data Retriever](https://www.cancerimagingarchive.net/tcia-data-retriever/) for its supported routes. New tabular manifests use one route column (`SeriesInstanceUID`, `imageUrl`, or `drs_uri`). Controlled transfers require explicit instruction, an official TCIA/CRDC manifest, and a user-specified valid JSON key path. Keep credentials local and private. For public images from an existing participant cohort, use `get_participant_download_plan` or the REST path `POST /participants/download-plan` and report unresolved coverage.

## Optional local guidance

Use the [repository quick start](https://github.com/kirbyju/tcia-query-skill#local-and-offline-quick-start) for manifest-pinned installation and choose the smallest profile that covers the task. With the full repo, use [the reference index](references/README.md) for detailed clinical, controlled-access, download, and viewer procedures. For explicit curator review of hidden records, use the [maintainer procedure](references/maintainer-operations.md) and keep those records separate from published discovery.
