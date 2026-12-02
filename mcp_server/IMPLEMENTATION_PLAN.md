# TCIA Query REST and MCP Implementation Plan (Historical)

This historical plan records the original design. For current information, see
the [REST and MCP reference](./README.md) and the
[REST and MCP deployment guide](./DEPLOYMENT.md).

## Goals

Build a read-only server surface that lets MCP clients, hosted LLMs, scripts,
and small web apps query TCIA-published dataset metadata without installing the
Codex skill or falling back to live WordPress scraping.

## Architecture

Follow the IDC-REST-MCP pattern:

1. Keep TCIA query behavior in a protocol-independent service layer
   (`tcia_query_mcp/service.py`).
2. Expose normal HTTP endpoints through FastAPI (`tcia_query_mcp/rest.py`).
3. Expose LLM-facing tools and guidance resources through MCP Python SDK 2's
   `MCPServer`
   (`tcia_query_mcp/server.py`).
4. Test the service layer directly, then add parity tests for REST/MCP as the
   server surface stabilizes.

## Data Sources And Release Contract

- Required V2 research core: `tcia_snapshot.sqlite`,
  `participant_inventory.sqlite`, and the top-level bundle manifest.
- Optional V2 detail: `public_non_dicom_metadata.sqlite`.
- Optional but supported: `controlled_access_metadata.sqlite`.
- Optional but supported: `clinical_metadata.sqlite`.

The base snapshot remains the TCIA provenance, visibility, release-history,
DOI, and access/license authority. Participant Inventory is the participant
identity and availability surface. Optional detail artifacts add file-grain
public non-DICOM, controlled-access, and patient-level clinical metadata.
NIfTI/pathology research detail is unified in the public non-DICOM artifact.
Standalone NIfTI and pathology databases are not part of the supported V2
service. Public DICOM detail stays in IDC.

## Tool Families

- Snapshot/version: `get_snapshot_info`, `get_dataset_versions`,
  `get_dataset_v1_releases`.
- Dataset discovery: `search_datasets`, `get_dataset`.
- Participant discovery: `search_participants`, `get_participant`,
  `get_participant_assets`, `get_dataset_participant_coverage`,
  `find_participant_link_issues`.
- Public non-DICOM: `find_public_non_dicom_assets`.
- Download/access: `get_current_downloads`, `summarize_access`,
  `find_dicom_annotations`.
- Controlled access: `find_controlled_access_datasets`,
  `get_controlled_access_files`.
- Clinical: `find_clinical_datasets`, `get_clinical_subjects`,
  `get_clinical_facts`, `get_clinical_conflicts`.

## Guardrails

- Do not expose arbitrary SQL, shell execution, or live WordPress scraping.
- Keep internal WordPress source state outside the public service contract.
- Use WordPress Collection and Analysis Result rows as the TCIA publication
  authority.
- Use WordPress-aligned Data Category, Data Type, and File Format facets for
  participant discovery, while keeping access independent and retaining
  modality/data-domain filters for compatibility.
- Expose geometry status and assessment counts without inferring coherence from
  file format alone.
- Split mixed-access datasets and never imply that all files are open.
- Keep this MCP server read-only; it does not transfer controlled payloads. Client
  agents may use official TCIA Data Retriever manifests after an authorized user
  supplies their JSON-key path, following the skill's controlled-access guidance.
- Use optional SQLite sidecars only as public metadata surfaces; they do not
  grant authorization.
- Scope clinical identities by `(short_title, subject_id)`, retain source
  provenance/conflicts, and flag dataset-scope inferred values.
- Use `scripts/tcia_v2_bundle.py install` so the top-level release fingerprint,
  component hashes, decompressed SQLite hashes, and integrity checks are
  validated together.

## Deployment Shape

Run the Git checkout, virtual environment, pip cache, logs, and snapshots under
a configurable runtime root such as `/srv/tcia-query-mcp` or a larger mounted
data volume. Keep only OS-managed service files, reverse-proxy configuration,
TLS material, and firewall rules outside that runtime root.
