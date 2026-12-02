# TCIA Query Skill

`tcia-query-skill` helps AI agents find, verify, cite, and access datasets
published by [The Cancer Imaging Archive
(TCIA)](https://www.cancerimagingarchive.net/about-the-cancer-imaging-archive-tcia/).

It uses TCIA's WordPress Collection Manager as the publication authority,
TCIA's Publications EndNote XML as the verified record of papers that analyzed
TCIA data, and a release-backed SQLite snapshot as its normal discovery layer.
It then routes users to the appropriate data system, such as IDC, CTDC,
General Commons, PathDB, DataCite, TCIA Data Retriever, or Aspera.

![TCIA Query Skill architecture showing source systems flowing into a verified metadata bundle and consistent access options](./docs/images/tcia-query-skill-architecture.png)

The skill brings metadata and provenance from authoritative source systems into
a verified release bundle, then supports different use cases through skill
guidance, MCP, REST, or local artifacts. The underlying imaging and supporting
data remain with the systems responsible for them.

Participant aggregates, harmonized clinical values, inferred labels, identity
groupings, and computed counts represent an additional layer of data curation
derived from the original datasets. The bundle and its MCP/REST projections
are discovery and analysis aids, not authoritative replacements for those
datasets. Verify authoritative dataset details on the TCIA WordPress Collection
or Analysis Result page and in its linked original supporting files. Validation
of a bundle does not establish source completeness or clinical correctness;
discrepancies should be checked against the sources and reported explicitly.

## What It Can Do

- Find TCIA Collections and Analysis Results by disease, body site, modality,
  data type, program, access level, license, DOI, or supporting data.
- Distinguish newly published datasets from datasets updated recently.
- Find current downloads, clinical metadata, annotations, segmentations,
  pathology slides, NIfTI files, and related Analysis Results.
- Search TCIA's verified analytical-use library for papers that analyzed TCIA datasets.
- Retrieve DataCite DOI metadata, author lists, event metrics, and formatted dataset citations.
- Route public DICOM through IDC and create viewer links or portable TCIA Data
  Retriever manifests.
- Explain controlled-access requirements without treating a public metadata
  record or manifest as authorization.

Example prompts:

- "Find TCIA datasets with breast MRI and tell me how to access them."
- "Which datasets were newly published or updated recently?"
- "Does this Collection have segmentations in a related Analysis Result?"
- "Find peer-reviewed papers using this TCIA dataset DOI."
- "Create a TCIA Data Retriever CSV for these Series Instance UIDs."
- "Is this dataset open, noncommercial, mixed, or controlled access?"

## Try The Hosted Demo

A read-only demonstration server exposes the same snapshot-backed query layer:

- **MCP endpoint:** [https://tcia.duckdns.org/mcp](https://tcia.duckdns.org/mcp)
- **REST API and Swagger UI:**
  [https://tcia.duckdns.org/v2/docs](https://tcia.duckdns.org/v2/docs)
- **OpenAPI document:**
  [https://tcia.duckdns.org/v2/openapi.json](https://tcia.duckdns.org/v2/openapi.json)

The MCP URL is a protocol endpoint, not a normal web page; configure it in an
MCP-capable client using streamable HTTP. The demo is intended for evaluation
and read-only queries. It does not expose arbitrary SQL, shell access, live
WordPress scraping, credentials, or controlled-data downloads. Availability
and capacity are not guaranteed. The routes under `/v2/` are the supported and
documented REST interface for new clients.

For ordinary one-off questions, use MCP when the agent supports it or the
REST API when the client can make HTTP requests without MCP. Browser-only
agents can use the canonical public routes documented under `references/`.
The server queries its already-installed validated bundle and returns compact
results, so the user does not need to download SQLite or JSONL artifacts.
Local artifacts remain available for offline use, bulk analysis, custom SQL,
pinned-release reproducibility, and operating another server.

See [API upgrade notes](./references/api-upgrade-notes.md) for compatibility,
migration, and client-visible protocol changes.

See [mcp_server/README.md](./mcp_server/README.md) for the REST and MCP surface,
and the [REST and MCP deployment guide](./mcp_server/DEPLOYMENT.md) for running
both interfaces on your own server.

## Install Or Use Locally

The repository follows the agent-skills layout: [SKILL.md](./SKILL.md) contains
the main instructions, with focused material under [references/](./references/)
and deterministic helpers under [scripts/](./scripts/).

The [reference directory guide](./references/README.md) distinguishes
agent-facing guidance, implementation/operations contracts, and checked-in
build inputs that must not be treated as disposable documentation.

Repository contributors and coding agents should also follow
[AGENTS.md](./AGENTS.md). Release-sensitive maintenance work has a separate
repo-local workflow under
[`.agents/skills/tcia-release-verification`](./.agents/skills/tcia-release-verification/),
so public query guidance remains distinct from build and release operations.
Agent-routing and answer-quality cases live under [`evals/`](./evals/).

### OpenAI Codex

For local experimentation, ask Codex's `$skill-installer` to install this
GitHub repository. You can also place or symlink the skill directory in a
supported `.agents/skills` location. See the current [OpenAI skill
documentation](https://learn.chatgpt.com/docs/build-skills) for supported
locations and distribution guidance.

### Other agents

Agent products differ in how they discover skills, attach repository files,
and permit local execution. This repository does not claim a tested native
installation path for every agent product. At minimum, the host must be able
to load `SKILL.md`; full local functionality also requires access to the
repository's references, Python scripts, SQLite files, and network sources.

For environments that cannot run Python or SQLite, use the hosted demo above
or follow [references/web-browser-llms.md](./references/web-browser-llms.md).

## Local And Offline Quick Start

Python 3 is required. These examples use `python3`; substitute your
environment's Python 3 launcher if it has a different name.

Skip this installation for routine questions when the hosted MCP or REST
service is available. The local path is intended for offline, bulk,
custom-SQL, pinned-release, or server-operation workflows.

Checking whether the installed skill guidance is current is separate and
lightweight:

```bash
python3 scripts/tcia_freshness.py check
```

That command validates local skill files and retrieves only the small
`skill_version.json` manifest when its six-hour cache expires. It never
downloads metadata artifacts or updates the skill automatically.

Only after choosing the local artifact workflow, install the manifest-pinned
research core. This fetches the base WordPress snapshot and compact Participant
Inventory as one validated release contract:

```bash
python3 scripts/tcia_v2_bundle.py install --profile research_core
```

Then run a snapshot-backed search:

```bash
python3 scripts/tcia_wordpress_search.py --query breast --limit 10
python3 scripts/tcia_wordpress_search.py --short-title TCGA-BRCA --json
```

The `cache/` directory is intentionally excluded from Git. The installer
stages a fingerprinted generation, checks bundle and component hashes, verifies
decompressed SQLite hashes, integrity, and declared foreign keys, and only then
atomically switches `cache/tcia-metadata-v2-latest/current`. Compatibility
symlinks preserve the existing flat paths and valid older installs migrate
automatically. If a first install is interrupted after compatibility links are
prepared, rerunning the same install command completes or repairs the
generation without manual cleanup. Downloads use bounded retries for transient
HTTP, rate-limit, truncation, and checksum failures and restart a fresh staging
file on each attempt. A successful install also removes obsolete
installer-managed files that are not selected by the new receipt. It does not
remove arbitrary files or maintainer build directories.

Inspect disk use and abandoned installer staging without deleting anything,
then explicitly apply the reported cleanup if needed:

```bash
python3 scripts/tcia_v2_bundle.py prune
python3 scripts/tcia_v2_bundle.py prune --apply
python3 scripts/tcia_v2_bundle.py rollback
```

Large `outputs/`, top-level `dist/`, and non-release directories under `cache/`
are build workspaces, not part of a normal installed skill. Diagnose them with
`du` before removing them; the installer deliberately does not delete those
operator-owned paths.

Install file-grain detail or verbose audit support only when needed:

```bash
python3 scripts/tcia_v2_bundle.py install --profile research_detail
python3 scripts/tcia_v2_bundle.py install --profile audit_support
```

`audit_support` includes the hash-pinned full
`tcia_correction_registry.sqlite` for correction provenance and release audit.
Routine `research_core` and `research_detail` installs exclude that database;
their top manifest still carries the compact correction decision-set digest,
counts, and source-health status used in the release fingerprint.

Most routine snapshot and manifest helpers use the Python standard library.
Install task-specific packages such as `idc-index`, `pydicom`, or `cdapython`
only when the requested workflow needs them. Maintainer/build dependencies are
documented in the relevant reference file rather than installed as one large
default bundle.

## Network Access And Allowlisting

For local use behind an outbound firewall, allow HTTPS (`TCP 443`) to the
domains needed by your selected workflow.

Core skill update and released snapshot access:

- `github.com`
- `api.github.com`
- `release-assets.githubusercontent.com`

Live snapshot building and primary TCIA metadata sources:

- `cancerimagingarchive.net`
- `www.cancerimagingarchive.net`
- `api.datacite.org`
- `pathdb.cancerimagingarchive.net`

Optional enrichments and routes:

- `general.datacommons.cancer.gov` for General Commons metadata
- `glioblastoma.alleninstitute.org` for the Allen IvyGAP clinical source
- `raw.githubusercontent.com` for selected public GitHub-hosted source files
- `tcia.duckdns.org` when using the hosted MCP/REST demo instead of local data

IDC/idc-index, CDA, package installation, and actual data transfer may require
additional service or object-storage domains determined by those tools and the
selected dataset. WordPress download records can also point to dataset-specific
hosts, including IBM Aspera Faspex services. Consequently, the list above
covers the skill's known fixed endpoints but cannot be an exhaustive allowlist
for every possible download. In a tightly restricted environment, start with
the core domains or use the hosted demo, then approve optional destinations for
the specific workflow rather than broadly allowing all external traffic.

## Skill And Metadata Freshness

### Skill guidance

Run `scripts/tcia_freshness.py check` near the start of a new substantive TCIA
task when the installed scripts are available. It checks local operational
files against the version manifest on GitHub `main`, caches successful remote
checks for six hours, and reports an update requirement instead of silently
replacing skill code. It does not check or download metadata artifacts.

### Hosted MCP/REST metadata

For ordinary remote queries, inspect the deployed fingerprint and timestamp
through MCP `get_snapshot_info` or REST `/v2/bundle`. Compare that fingerprint
with the small current bundle manifest only when latest-published status
matters. If the hosted service is behind, report deployment lag; do not direct
the user to download local artifacts merely to answer a routine question.

### Local artifact metadata

The base snapshot is normally rebuilt once daily at 2:17 AM
America/New_York, followed by the bundle producer. Users who have explicitly
chosen offline, bulk, custom-SQL, pinned-release, or server-operation work can
run the bundle installer to compare and refresh the checksum-verified local
profile. MCP/REST users do not need a local artifact refresh.

If network verification fails, local results are offline/unverified and should
not be described as current. See [references/snapshots.md](./references/snapshots.md)
for release assets, sidecar behavior, schema/version details, and maintainer
workflows.

The default release contract is the moving `tcia-metadata-v2-latest` tag, with
immutable releases retained for reproducibility. Research-core contains the
base snapshot and compact Participant Inventory; file-grain detail and verbose
audit evidence are optional. See
[references/artifact-model.md](./references/artifact-model.md).

## Documentation Map

- [SKILL.md](./SKILL.md): agent workflow, routing rules, and guardrails
- [references/routing.md](./references/routing.md): source and access routing
- [references/README.md](./references/README.md): reference categories and maintenance rules
- [references/schema.md](./references/schema.md): SQLite views and query patterns
- [references/snapshots.md](./references/snapshots.md): freshness and releases
- [references/artifact-model.md](./references/artifact-model.md): public non-DICOM and Participant Inventory contracts
- [references/clinical.md](./references/clinical.md): patient-level clinical data
- [references/controlled-access.md](./references/controlled-access.md): controlled-access policy and authorized Data Retriever use
- [references/nifti.md](./references/nifti.md): unified NIfTI metadata
- [references/pathology.md](./references/pathology.md): unified PathDB/Aspera pathology metadata
- [references/pathdb-public-pathology.md](./references/pathdb-public-pathology.md): public PathDB slide metadata and routing
- [references/idc-public-dicom.md](./references/idc-public-dicom.md): public IDC discovery, preview, manifests, and downloads
- [references/nbia-public-dicom-fallback.md](./references/nbia-public-dicom-fallback.md): NBIA fallback and legacy `.tcia` manifests
- [references/datacite-doi-relationships.md](./references/datacite-doi-relationships.md): DOI metadata and related external records
- [references/publications.md](./references/publications.md): verified publication searches
- [references/visualization.md](./references/visualization.md): viewer routing
- [mcp_server/README.md](./mcp_server/README.md): local MCP/REST service
- [references/api-upgrade-notes.md](./references/api-upgrade-notes.md): client-visible API changes
- [references/maintainer-operations.md](./references/maintainer-operations.md): build and raw-source operations

## Scope And Safety

This repository helps agents find and explain TCIA data. It does not grant
access to restricted datasets, replace TCIA's official policies, or provide
medical, legal, or regulatory conclusions about dataset suitability. Always
preserve source provenance and distinguish local validation, published release
artifacts, and deployed service status.
