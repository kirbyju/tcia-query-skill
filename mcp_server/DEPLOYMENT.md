# TCIA Query REST and MCP Deployment

This guide is written for Linux operators who want to host the TCIA query REST
API and MCP endpoint. They are equal, read-only interfaces over the same service
layer and validated release bundle: REST supports ordinary HTTP clients and
OpenAPI tooling, while MCP supports MCP-capable agents. A production host can
run either interface, but the examples below install and verify both.
For connection URLs, supported MCP tools, and REST behavior, see the
[REST and MCP client reference](./README.md).

## How The Deployment Works

Both services answer most requests by reading local SQLite databases. A JSON
manifest describes the installed metadata bundle, including its fingerprint and
component versions. GitHub Actions runs the scheduled metadata refresh and
publishes a new bundle to GitHub Releases when validation passes.

Your server updates on its own schedule. Use cron, a systemd timer, or your
configuration-management system to bring the installed bundle up to the intended
release. Review application code and locked dependency updates separately and
deploy them when needed. A metadata-only refresh can use the existing code when
it supports the new bundle. After a change, restart both services and verify
that they serve the intended fingerprint and agree on a sample query.

The `mcp_server/` directory name is the existing Python package/import path; it
contains both REST and MCP code. The neutral runtime directory used below is an
operator-selected server path and does not require renaming that package.

Use Python 3.12 to match repository CI. The host also needs Git, Python virtual
environment support, current CA certificates, systemd, and a reverse proxy or
gateway for shared access. It uses generic paths; choose a runtime root that
fits your server. If the root partition is small, put the runtime root on a
larger mounted volume.

### Size the runtime volume

Start with **25 GiB available for this deployment** for `research_detail` and
check the estimate against the release you plan to install. As a reference,
the [December 2, 2026 release](https://github.com/kirbyju/tcia-query-skill/releases/tag/tcia-metadata-v2-2026.12.02-ed076126214e)
downloads about 0.9 GiB for that profile. A prior
local `research_detail` installation measured about 5 GiB on disk. SQLite
databases are decompressed during installation, so the GitHub asset sizes
estimate download traffic rather than installed size.

To size a volume, budget for three installed generations (active, rollback,
and incoming), plus the largest compressed SQLite asset being unpacked. Add
space for the checkout, virtual environment, pip cache, and growth. Budget for
logs wherever journald stores them. The installer may share unchanged files
between generations, but sizing for full copies leaves room when they change.
Recalculate for `audit_support` or if you retain more generations.

Before each update, check `df -h "$TCIA_V2_INSTALL_DIR"` once the install
directory exists. With the active and rollback copies already on disk, free
space should cover the incoming installed generation plus its largest compressed
SQLite asset, with room for growth. Track current usage with
`sudo -u tcia-query du -sh "$TCIA_V2_INSTALL_DIR"`, and measure the new profile in a test install if the
release is substantially larger or the volume is close to its limit.

## 1. Create A Service Account And Runtime Root

From the operator account that will perform updates, create a directory for
the Git checkout, virtual environment, pip cache, and SQLite snapshots:

```bash
sudo useradd --system --user-group --home-dir /srv/tcia-query-service \
  --shell /usr/sbin/nologin tcia-query
sudo install -d -o "$(id -un)" -g tcia-query -m 2750 \
  /srv/tcia-query-service /srv/tcia-query-service/pip-cache
sudo install -d -o tcia-query -g tcia-query -m 0750 /srv/tcia-query-service/cache
umask 0027
export TCIA_QUERY_ROOT=/srv/tcia-query-service
```

Adapt the account-creation command to the Linux distribution and local identity
management policy. `/srv/tcia-query-service` is only an example. On
storage-constrained hosts, use a path on a larger data partition. Run checkout,
environment, and dependency installation commands as the operator. Run the
bundle installer as the service account, which must be able to read the
checkout and write to the bundle directory. The running systemd units mount
that directory read-only.

## 2. Check Out The Repo

```bash
cd "$TCIA_QUERY_ROOT"
git clone https://github.com/kirbyju/tcia-query-skill.git
cd "$TCIA_QUERY_ROOT/tcia-query-skill"
```

If your organization mirrors or forks this repo, clone that URL instead.

## 3. Create A Virtual Environment

Keep the virtual environment and pip cache under the runtime root:

```bash
python3.12 -m venv "$TCIA_QUERY_ROOT/.venv"
export PIP_CACHE_DIR="$TCIA_QUERY_ROOT/pip-cache"
"$TCIA_QUERY_ROOT/.venv/bin/python" -m pip install --upgrade pip
"$TCIA_QUERY_ROOT/.venv/bin/python" -m pip install --require-hashes \
  -r "$TCIA_QUERY_ROOT/tcia-query-skill/requirements-server.lock"
```

## 4. Install the V2 Release Contract

Set one server-local V2 installation directory:

```bash
export TCIA_V2_INSTALL_DIR="$TCIA_QUERY_ROOT/cache/tcia-metadata-v2-latest"
export TCIA_SNAPSHOT_DB="$TCIA_V2_INSTALL_DIR/tcia_snapshot.sqlite"
export TCIA_PARTICIPANT_INVENTORY_DB="$TCIA_V2_INSTALL_DIR/participant_inventory.sqlite"
export TCIA_PUBLIC_NON_DICOM_METADATA_DB="$TCIA_V2_INSTALL_DIR/public_non_dicom_metadata.sqlite"
export TCIA_CONTROLLED_ACCESS_METADATA_DB="$TCIA_V2_INSTALL_DIR/controlled_access_metadata.sqlite"
export TCIA_CLINICAL_METADATA_DB="$TCIA_V2_INSTALL_DIR/clinical_metadata.sqlite"
export TCIA_V2_BUNDLE_MANIFEST="$TCIA_V2_INSTALL_DIR/tcia_metadata_v2_bundle_manifest.json"
```

Install and verify the research core plus file-grain detail:

```bash
cd "$TCIA_QUERY_ROOT/tcia-query-skill"
sudo -u tcia-query "$TCIA_QUERY_ROOT/.venv/bin/python" scripts/tcia_v2_bundle.py install \
  --profile research_detail --install-dir "$TCIA_V2_INSTALL_DIR"
```

The installer builds a fingerprinted generation, validates all selected
payloads, and atomically switches the `current` pointer. Compatibility symlinks
keep every path shown above working. The current generation and at least one
verified prior generation are retained; inspect them with `prune` and roll back
without downloading with:

```bash
sudo -u tcia-query "$TCIA_QUERY_ROOT/.venv/bin/python" scripts/tcia_v2_bundle.py rollback \
  --install-dir "$TCIA_V2_INSTALL_DIR"
```

The first install after this feature automatically migrates a valid legacy
flat directory. It does not change `TCIA_V2_INSTALL_DIR` or any individual
database environment variable.

`research_core` includes the base snapshot and Participant Inventory. Use
`--profile research_core` for an installation that only needs those components.
`research_detail` includes the core and adds unified public non-DICOM,
controlled-access, and clinical detail. Install the selected profile once.
NIfTI and pathology discovery are provided by the unified public non-DICOM
artifact; the streamlined release does not publish standalone NIfTI or pathology
SQLite files. Do not export `TCIA_NIFTI_METADATA_DB` or
`TCIA_PATHOLOGY_METADATA_DB` for this V2 installation.

Install `audit_support` only when the host needs verbose audit databases or the
full correction registry. That profile includes `research_detail`; the compact
correction decision-set digest, counts, and source-health status remain visible
in the top bundle manifest without installing the registry SQLite.

## 5. Smoke Test REST And MCP

Run the MCP HTTP endpoint locally:

```bash
cd "$TCIA_QUERY_ROOT/tcia-query-skill"
sudo -u tcia-query env TCIA_V2_INSTALL_DIR="$TCIA_V2_INSTALL_DIR" \
  "$TCIA_QUERY_ROOT/.venv/bin/python" -m mcp_server \
  --transport http --host 127.0.0.1 --port 8765
```

In another terminal, run the REST API:

```bash
cd "$TCIA_QUERY_ROOT/tcia-query-skill"
sudo -u tcia-query env TCIA_V2_INSTALL_DIR="$TCIA_V2_INSTALL_DIR" \
  "$TCIA_QUERY_ROOT/.venv/bin/python" -m mcp_server.tcia_query_mcp.rest \
  --host 127.0.0.1 --port 8766
```

Check REST health and the installed bundle contract:

```bash
curl -fsS http://127.0.0.1:8766/v2/live
curl -fsS http://127.0.0.1:8766/v2/ready
curl -fsS http://127.0.0.1:8766/v2/bundle
```

Confirm the returned bundle fingerprint, component schema versions, installed
profile, and detail capabilities before switching traffic. The endpoint reads
only the manifest and installer state; it does not recount large SQLite views.
For MCP, connect a local MCP client to:

```text
http://127.0.0.1:8765/mcp
```

The MCP server also supports stdio for local desktop/client use:

```bash
sudo -u tcia-query env TCIA_V2_INSTALL_DIR="$TCIA_V2_INSTALL_DIR" \
  "$TCIA_QUERY_ROOT/.venv/bin/python" -m mcp_server --transport stdio
```

## 6. Install Both Systemd Services

Copy the shared environment example and both service units. Edit every path,
user, group, port, and environment value for your server:

```bash
sudo install -d -o root -g tcia-query -m 0750 /etc/tcia-query
sudo install -o root -g tcia-query -m 0640 \
  mcp_server/systemd/tcia-query.env.example \
  /etc/tcia-query/tcia-query.env
sudo cp mcp_server/systemd/tcia-query-mcp.service.example \
  /etc/systemd/system/tcia-query-mcp.service
sudo cp mcp_server/systemd/tcia-query-rest.service.example \
  /etc/systemd/system/tcia-query-rest.service
sudo editor /etc/tcia-query/tcia-query.env
sudo editor /etc/systemd/system/tcia-query-mcp.service
sudo editor /etc/systemd/system/tcia-query-rest.service
sudo systemctl daemon-reload
sudo systemctl enable --now tcia-query-mcp tcia-query-rest
```

The examples send process logs to journald. Verify startup with
`systemctl status` and `journalctl -u` for
each unit. Keep the shared environment file server-local and out of Git.

## 7. Put A Gateway In Front

For shared or public use, keep MCP and REST bound to `127.0.0.1` and put a
gateway in front:

- HTTPS termination
- authentication or IP allowlisting
- request size/time limits
- access logs
- firewall rules that block direct external access to the Uvicorn ports

The MCP transport disables FastMCP DNS-rebinding protection by default because
deployments commonly sit behind a reverse proxy. To enable it, set:

```text
TCIA_MCP_DNS_REBINDING_PROTECTION=true
TCIA_MCP_ALLOWED_HOSTS=mcp.example.org
TCIA_MCP_ALLOWED_ORIGINS=https://mcp.example.org
```

## 8. Update REST And MCP

For a metadata refresh, use the same install directory as the running services.
Use `--tag` with an immutable GitHub release tag to deploy a specific reviewed
bundle. Without `--tag`, the installer uses the moving latest release.

```bash
cd "$TCIA_QUERY_ROOT/tcia-query-skill"
sudo -u tcia-query "$TCIA_QUERY_ROOT/.venv/bin/python" scripts/tcia_v2_bundle.py install \
  --profile research_detail --install-dir "$TCIA_V2_INSTALL_DIR" &&
  sudo systemctl restart tcia-query-mcp tcia-query-rest
```

### Schedule updates and handle failures

Use the installer in this repository as the update command for a standalone
REST/MCP deployment. An existing generation that matches the requested bundle
can be revalidated and reused without downloading its payloads. The installer
validates a new generation before switching the active pointer, so a failed
download or validation leaves the existing generation in service. It retains a
verified prior generation when available. These generations support bundle
rollback. Keep the previous code revision and its dependency environment
available separately for application rollback.

Have your scheduled job prevent overlapping updates, log failures, and alert the
operator if a refresh fails. Restart only after successful installation and
when the active bundle or application changed. If checks fail after activation,
restore the prior bundle or application revision as appropriate, restart both
services, and repeat the checks below. Automatic recovery after a failed service
check belongs in the host's update job. The bundle installer validates the
artifacts and switches the active pointer.

### Existing operator upgrade answer

Existing MCP/REST operators do **not** need an extra migration command or new
path configuration. Keep the normal sequence: pull the reviewed code, install
or update dependencies from `requirements-server.lock` with `--require-hashes`,
run the same `tcia_v2_bundle.py install --profile ...`
command, restart the services, then reconnect clients that cache MCP sessions.
The installer performs the one-time flat-layout migration automatically.
Operators should additionally confirm `/v2/bundle` reports the intended
fingerprint and source-health summary after restart. Rollback is optional and
uses the command above; restart and reconnect after selecting the prior
generation.

The neutral `/srv/tcia-query-service` path and `tcia-query` account in this
guide are examples. Existing deployments using `/srv/tcia-query-mcp`,
`TCIA_MCP_ROOT`, or a `tcia-mcp` account do not need to rename or migrate them.

Compatibility aliases are restored for installer-managed paths recorded by a
valid receipt. This is not a promise to preserve arbitrary operator-created
files or symlinks in the install directory.

Set the repository Actions variable `TCIA_V2_DEPLOYED_INFO_URL` to the deployed
snapshot/bundle-info JSON endpoint if release jobs should compare the published
fingerprint with the deployed fingerprint. This check reports lag but does not
perform deployment.

### Installer validation and progress

The update optimization is part of this repository's
`scripts/tcia_v2_bundle.py`; standalone MCP/REST deployments receive it by
updating this checkout and using the same install command. No additional
installer or deployment-specific copy is required.

The installer writes per-asset download, decompression, SQLite integrity, and
foreign-key check timings to stderr while preserving the JSON result on stdout.
Each selected database receives full validation before activation. Cleanup can
reuse that verification within the same install invocation only if the exact
files and their identity, size, mode, modification time, and change time remain
unchanged. Other generations and separate commands validate independently.
There is no persistent verification bypass or SQLite cache-size override.

## 9. Verify REST And MCP Parity

After installation or update, require both interfaces to report the intended
release before declaring the deployment complete:

- REST: check `/v2/live`, `/v2/ready`, `/v2/bundle`, and `/v2/openapi.json`, then
  run one bounded `POST /v2/datasets/search` request.
- MCP: initialize or discover the server, list tools, call
  `get_snapshot_info`, and run the equivalent bounded dataset search.
- Confirm REST and MCP return the same release fingerprint and equivalent query
  result. Restarted MCP clients may need to reconnect because sessions can cache
  server state.

For rollback, select the prior installer-managed generation, restart both
services, reconnect MCP clients, and repeat the same fingerprint and bounded
query checks.

## Repository Vs Server State

Keep these in GitHub:

- MCP/REST source code
- tests
- reusable docs
- example service files

Keep these server-local:

- virtual environments
- pip caches
- downloaded SQLite files and manifests
- logs
- actual `/etc/systemd/system/*.service` files
- the configured systemd environment file
- TLS certificates, auth config, firewall rules, domains, and secrets


## Optional Network Access For Public DICOM Download Plans

If clients need download plans for public DICOM images for selected participants,
allow outbound HTTPS from the server to `api.imaging.datacommons.cancer.gov`
(TCP 443). The REST route `POST /v2/participants/download-plan` and MCP tool
`get_participant_download_plan` use the Imaging Data Commons API to look up
current image-series metadata. The lookup does not transfer image files.

If your deployment only needs snapshot-backed queries such as dataset search
and participant summaries, no firewall change for IDC is needed. Without IDC
access, requests that need this live lookup fail while snapshot-backed queries
continue to work. This runtime access is separate from the outbound GitHub
access used during installation and updates.
