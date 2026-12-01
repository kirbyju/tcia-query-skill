import json
import re
import shlex
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "build-metadata-v2-preview.yml"
SOURCE_WORKFLOW = ROOT / ".github" / "workflows" / "update-snapshot.yml"
RESUME_WORKFLOW = ROOT / ".github" / "workflows" / "resume-metadata-v2-release.yml"
BUNDLE_MANIFEST = "tcia_metadata_v2_bundle_manifest.json"


def run_workflow_step(
    workflow: Path, name: str, directory: Path, setup: str = ""
) -> subprocess.CompletedProcess[str]:
    step = workflow.read_text().split(f"      - name: {name}\n", 1)[1]
    shell = step.split("\n      - name:", 1)[0].split("        run: |\n", 1)[1]
    python = shlex.quote(sys.executable)
    script = f"python() {{ {python} \"$@\"; }}\n{setup}\n{textwrap.dedent(shell)}"
    return subprocess.run(
        ["bash", "-c", script], cwd=directory, capture_output=True, text=True
    )


class ReleaseWorkflowContractTests(unittest.TestCase):
    def test_stable_publication_is_scoped_to_main(self) -> None:
        build = WORKFLOW.read_text()
        trigger = build.split("  workflow_run:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertIn("    branches: [main]", trigger)
        self.assertIn("github.event.workflow_run.conclusion == 'success'", build)
        self.assertIn("github.event.workflow_run.head_repository.full_name == github.repository", build)
        resume = RESUME_WORKFLOW.read_text()
        self.assertIn("if: github.ref == 'refs/heads/main'", resume)
        self.assertIn('git merge-base --is-ancestor "$PRODUCER_SHA" "$MAIN_WORKFLOW_SHA"', resume)
        self.assertIn("group: tcia-metadata-v2", build)
        self.assertIn("group: tcia-metadata-v2", resume)
        guard = resume.index("Reject candidates based on a superseded release")
        self.assertLess(guard, resume.index("Attest resumed validated"))
        self.assertLess(guard, resume.index("Publish immutable"))

    def test_semantic_report_uses_the_captured_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for directory, digest in (("dist", "a" * 64), ("previous-v2", "b" * 64)):
                (root / directory).mkdir()
                (root / directory / BUNDLE_MANIFEST).write_text(
                    json.dumps({"release_fingerprint": digest})
                )
            setup = f"""
                python() {{
                    if [ "$1" = scripts/tcia_metadata_change_report.py ]; then
                        printf '%s\\n' "$@"
                    else
                        {shlex.quote(sys.executable)} "$@"
                    fi
                }}
            """
            result = run_workflow_step(WORKFLOW, "Generate exact semantic change report", root, setup)
            self.assertEqual(result.returncode, 0, result.stderr)
            args = result.stdout.splitlines()
            self.assertEqual(args[args.index("--baseline-fingerprint") + 1], "a" * 64)
            (root / "dist" / BUNDLE_MANIFEST).unlink()
            result = run_workflow_step(WORKFLOW, "Generate exact semantic change report", root, setup)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")

    def test_resume_requires_current_latest_and_a_matching_report(self) -> None:
        baseline = "a" * 64
        for report, latest, expected_error in (
            (baseline, baseline, ""),
            (baseline, "b" * 64, "differs from stable latest"),
            ("b" * 64, baseline, "does not match its baseline manifest"),
            ("", baseline, "does not match its baseline manifest"),
            (baseline, None, "latest unavailable"),
        ):
            with self.subTest(report=report, latest=latest), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for directory in ("dist", "cache/reports", "resume-latest"):
                    (root / directory).mkdir(parents=True)
                (root / "dist" / BUNDLE_MANIFEST).write_text(
                    json.dumps({"release_fingerprint": baseline})
                )
                (root / "cache/reports/metadata_change_report_final.json").write_text(
                    json.dumps({"baseline_release_fingerprint": report})
                )
                if latest is not None:
                    (root / "resume-latest" / BUNDLE_MANIFEST).write_text(
                        json.dumps({"release_fingerprint": latest})
                    )
                setup = f"""
                    gh() {{
                        [ "$*" = "release download tcia-metadata-v2-latest --pattern {BUNDLE_MANIFEST} --dir resume-latest" ] || return 2
                        if [ ! -f resume-latest/{BUNDLE_MANIFEST} ]; then
                            echo "latest unavailable" >&2
                            return 1
                        fi
                    }}
                """
                result = run_workflow_step(
                    RESUME_WORKFLOW, "Reject candidates based on a superseded release", root, setup
                )
                if expected_error:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(expected_error, result.stderr)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_collection_coverage_floor_uses_reviewed_nlst_imaging_scope(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("removes 35,449 clinical-only", workflow)
        self.assertIn("--min-collection-participants 89500", workflow)
        self.assertNotIn("--min-collection-participants 124674", workflow)

    def test_resume_review_is_append_only_and_cannot_change_producer_inputs(self):
        text = RESUME_WORKFLOW.read_text()
        for marker in (
            "plan['current_producer_commit'] == os.environ['PRODUCER_SHA']",
            "plan['mode'] == 'full'",
            "run['event'] == 'workflow_run'",
            "run['path'] == '.github/workflows/build-metadata-v2-preview.yml'",
            "run['conclusion'] == 'failure'",
            'git merge-base --is-ancestor "$PRODUCER_SHA" "$REVIEW_COMMIT"',
            'assert changed <= allowed',
            'Review edits or removes an existing approval',
            'Non-semantic declarations changed',
            'semantic_review_input_sha256',
            'semantic_review_commit',
            'candidate_producer_commit',
            '--fail-on-unexplained-high',
            'Run V2 contract tests on the original producer',
        ):
            self.assertIn(marker, text)
        self.assertLess(text.index('Verify retained candidate producer'), text.index('Download retained V2 candidate'))
        self.assertLess(text.index('Download retained V2 candidate'), text.index('Verify candidate source producer'))
        self.assertLess(text.index('Verify candidate source producer'), text.index('Import optional append-only'))
        self.assertLess(text.index('Import optional append-only'), text.index('Replay and consume'))
        self.assertLess(text.index('Run V2 contract tests'), text.index('Publish immutable'))
        whitelist = text[text.index('allowed = {'):text.index('changed = set')]
        self.assertNotIn('scripts/tcia_participant_inventory.py', whitelist)
        self.assertNotIn('references/reviewed_participant_identity_v1.json', whitelist)

    def test_correction_registry_is_verified_built_and_strictly_consumed(self) -> None:
        source = SOURCE_WORKFLOW.read_text(encoding="utf-8")
        downstream = WORKFLOW.read_text(encoding="utf-8")
        for marker in (
            "validate-selection",
            "previous/immutable-release.json",
            "tcia_correction_registry.py link-release",
            "--snapshot dist/tcia_snapshot.sqlite",
            "--snapshot-manifest dist/tcia_snapshot_manifest.json",
            "--gzip-out dist/tcia_correction_registry.sqlite.gz",
            "--manifest-out dist/tcia_correction_registry_manifest.json",
            "--explanations-db dist/tcia_correction_registry.sqlite",
            "--fail-on-unexplained-high",
        ):
            self.assertIn(marker, source)
        self.assertIn("--explanations-db cache/tcia_correction_registry.sqlite", downstream)
        self.assertIn("--fail-on-unexplained-high", downstream)

    def test_source_failure_uploads_nonrelease_diagnostics_without_release_input(self) -> None:
        source = SOURCE_WORKFLOW.read_text(encoding="utf-8")
        diagnostic_step = source.index("Upload non-release semantic-gate diagnostics")
        source_upload = source.index("Upload validated V2 source inputs")
        self.assertLess(diagnostic_step, source_upload)
        self.assertIn("Initialize diagnostics-only status", source)
        self.assertIn("Finalize diagnostics-only status", source)
        self.assertIn("if: ${{ always() }}", source)
        diagnostic_header = source[
            source.index("Upload non-release semantic-gate diagnostics"):
            source.index("uses: actions/upload-artifact", diagnostic_step)
        ]
        self.assertIn("continue-on-error: true", diagnostic_header)
        self.assertIn(
            "tcia-metadata-v2-diagnostics-${{ github.run_id }}-${{ github.run_attempt }}",
            source,
        )
        self.assertIn("dist/metadata_change_report.json", source)
        self.assertIn("dist/metadata_change_report.md", source)
        self.assertIn("dist/metadata_diagnostic_status.json", source)
        self.assertIn("if-no-files-found: error", source)
        self.assertIn("retention-days: 30", source)
        diagnostic_block = source[diagnostic_step:source_upload]
        self.assertNotIn("GH_TOKEN", diagnostic_block)
        self.assertNotIn(".sqlite.gz", diagnostic_block)
        self.assertNotIn("dist/*_manifest.json", diagnostic_block)
        self.assertNotIn("requirements-build.lock", diagnostic_block)
        self.assertNotIn("requirements-server.lock", diagnostic_block)
        self.assertNotIn("tcia-metadata-v2-source", diagnostic_block)
        validated_block = source[source_upload:]
        self.assertNotIn("tcia-metadata-v2-diagnostics", validated_block)
        self.assertNotIn("metadata_diagnostic_status.json", validated_block)

    def test_prior_release_api_failure_cannot_establish_correction_baseline(self) -> None:
        source = SOURCE_WORKFLOW.read_text(encoding="utf-8")
        marker = "Import only a verified prior correction registry"
        block = source[source.index(marker):source.index("Build and package the correction registry")]
        self.assertIn("if ! gh api", block)
        self.assertIn("Prior V2 release retrieval failed", block)
        self.assertIn("exit 1", block)
        self.assertNotIn("No prior V2 release exists", block)

    def test_prior_registry_is_verified_upgraded_then_linked(self) -> None:
        source = SOURCE_WORKFLOW.read_text(encoding="utf-8")
        block = source[
            source.index("Import only a verified prior correction registry"):
            source.index("Build and package the correction registry")
        ]
        self.assertIn("tcia_correction_registry.py stage-prior", block)
        self.assertIn("--prior previous/tcia_correction_registry.sqlite", block)
        self.assertIn("--out dist/tcia_correction_registry.sqlite", block)
        self.assertIn(
            "tcia_correction_registry.py validate \\\n                --db dist/tcia_correction_registry.sqlite",
            block,
        )
        self.assertNotIn("--db previous/tcia_correction_registry.sqlite", block)
        self.assertLess(block.index("validate-published"), block.index("stage-prior"))
        self.assertLess(block.index("stage-prior"), block.index("link-release"))

    def test_source_first_registry_bootstrap_is_explicit_and_narrow(self) -> None:
        source = SOURCE_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("record-initial-bootstrap", source)
        self.assertIn("--prior-manifest previous/tcia_metadata_v2_bundle_manifest.json", source)
        self.assertIn("--prior-release-json previous/release.json", source)
        self.assertIn("tcia_correction_registry_bootstrap_evidence.json", source)
        self.assertRegex(
            source,
            r"if \[ -s previous/tcia_metadata_v2_bundle_manifest\.json \] && \\\n+\s+! jq -e '.assets\[\"tcia_correction_registry\.sqlite\.gz\"\]'",
        )

    def test_ci_and_operator_runtime_use_same_exact_hash_locked_versions(self) -> None:
        runtime = (ROOT / "mcp_server" / "requirements.txt").read_text(encoding="utf-8")
        requirements = [
            line.strip()
            for line in runtime.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertTrue(requirements)
        self.assertTrue(all("==" in requirement for requirement in requirements))
        self.assertEqual(
            [
                line.strip()
                for line in (ROOT / "requirements-ci.txt").read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            ],
            ["--require-hashes", "-r requirements-server.lock"],
        )
        lock = (ROOT / "requirements-server.lock").read_text(encoding="utf-8")
        for requirement in requirements:
            name, version = requirement.split("==", 1)
            locked_name = name.split("[", 1)[0]
            self.assertRegex(lock, rf"(?m)^{re.escape(locked_name)}=={re.escape(version)}(?: |$)")
        self.assertIn("--hash=sha256:", lock)

    def test_producer_workflows_install_hash_locked_build_dependencies(self) -> None:
        for relative in (
            ".github/workflows/build-metadata-v2-preview.yml",
            ".github/workflows/update-snapshot.yml",
        ):
            workflow = (ROOT / relative).read_text(encoding="utf-8")
            self.assertIn(
                "python -m pip install --require-hashes --requirement requirements-build.lock",
                workflow,
            )
            self.assertNotIn("pip install --requirement requirements-build.txt", workflow)
        build_lock = (ROOT / "requirements-build.lock").read_text(encoding="utf-8")
        self.assertIn("--hash=sha256:", build_lock)

    def test_controlled_source_validation_is_fail_closed(self) -> None:
        source = SOURCE_WORKFLOW.read_text(encoding="utf-8")
        marker = "Validate controlled-access metadata"
        block = source[source.index(marker):source.index("Prepare previous clinical metadata")]
        self.assertIn("--require-complete-sources", block)

    def test_pathdb_identity_preflight_runs_before_expensive_source_builds(self) -> None:
        source = SOURCE_WORKFLOW.read_text(encoding="utf-8")
        preflight = source.index(
            "Reconcile PathDB rows with WordPress publication identity"
        )
        plan = source.index("Plan selective component release")
        controlled = source.index("Build controlled-access metadata")
        self.assertLess(preflight, plan)
        self.assertLess(preflight, controlled)
        block = source[preflight:plan]
        self.assertIn("preflight-pathdb-identities", block)
        self.assertIn("--github-actions", block)
        self.assertIn("dist/pathdb_wordpress_identity_preflight.json", block)
        diagnostic_upload = source[
            source.index("Upload non-release semantic-gate diagnostics"):
            source.index("Upload validated V2 source inputs")
        ]
        validated_upload = source[source.index("Upload validated V2 source inputs"):]
        self.assertIn("dist/pathdb_wordpress_identity_preflight.json", diagnostic_upload)
        self.assertIn("dist/pathdb_wordpress_identity_preflight.json", validated_upload)

    def test_controlled_source_build_has_bounded_runtime(self) -> None:
        source = SOURCE_WORKFLOW.read_text(encoding="utf-8")
        start = source.index("Build controlled-access metadata")
        end = source.index("Validate controlled-access metadata")
        block = source[start:end]
        self.assertIn("timeout-minutes: 30", block)
        self.assertIn("--artifact-socket-timeout-seconds 30", block)
        self.assertIn("--artifact-total-timeout-seconds 300", block)
        self.assertIn("--artifact-max-bytes 1073741824", block)

    def test_controlled_source_refresh_has_independent_wordpress_bound_reuse(self) -> None:
        source = SOURCE_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("refresh_controlled_access:", source)
        self.assertIn("Plan controlled-access component refresh", source)
        self.assertIn("plan-controlled", source)
        self.assertIn("dist/tcia_controlled_access_release_plan.json", source)
        diagnostic_upload = source[
            source.index("Upload non-release semantic-gate diagnostics"):
            source.index("Upload validated V2 source inputs")
        ]
        validated_upload = source[source.index("Upload validated V2 source inputs"):]
        self.assertIn("dist/tcia_controlled_access_release_plan.json", diagnostic_upload)
        self.assertIn("dist/tcia_controlled_access_release_plan.json", validated_upload)
        reuse = source[
            source.index("Carry forward verified controlled-access metadata for full release"):
            source.index("Build controlled-access metadata")
        ]
        self.assertIn("validate-selection", reuse)
        self.assertIn("materialize-reuse-manifests", reuse)
        self.assertIn("--component controlled_access", reuse)
        build = source[
            source.index("Build controlled-access metadata"):
            source.index("Validate controlled-access metadata")
        ]
        self.assertIn("steps.controlled.outputs.mode == 'rebuild'", build)
        self.assertIn("--require-complete-sources", source)

    def test_clinical_refresh_has_bounded_independent_reuse(self) -> None:
        source = SOURCE_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("Plan clinical component refresh", source)
        self.assertIn("plan-clinical", source)
        self.assertIn("daily authoritative clinical observation", source)
        self.assertIn("--current-controlled-manifest", source)
        self.assertIn("dist/tcia_clinical_release_plan.json", source)
        diagnostic_upload = source[
            source.index("Upload non-release semantic-gate diagnostics"):
            source.index("Upload validated V2 source inputs")
        ]
        validated_upload = source[source.index("Upload validated V2 source inputs"):]
        self.assertIn("dist/tcia_clinical_release_plan.json", diagnostic_upload)
        self.assertIn("dist/tcia_clinical_release_plan.json", validated_upload)
        reuse = source[
            source.index("Carry forward verified clinical metadata for full release"):
            source.index("Prepare previous clinical metadata")
        ]
        self.assertIn("validate-selection", reuse)
        self.assertIn("materialize-reuse-manifests", reuse)
        self.assertIn("--component clinical", reuse)
        build = source[
            source.index("Build patient-level clinical metadata"):
            source.index("Validate patient-level clinical metadata")
        ]
        self.assertIn("steps.clinical.outputs.mode == 'rebuild'", build)

    def test_participant_refresh_reuses_inventory_and_audit_as_verified_pair(self) -> None:
        downstream = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("Plan participant inventory refresh", downstream)
        self.assertIn("plan-participant", downstream)
        self.assertIn("dist/tcia_participant_release_plan.json", downstream)
        plan = downstream[
            downstream.index("Plan participant inventory refresh"):
            downstream.index("Carry forward verified participant inventory pair")
        ]
        for component in ("controlled-access", "clinical"):
            self.assertIn(f"--{component}-manifest", plan)
        for component in ("snapshot", "public-non-dicom", "public-non-dicom-audit"):
            self.assertIn(f"--{component}-db", plan)
        self.assertIn('--current-commit "$PRODUCER_SHA"', plan)
        self.assertNotIn("$GITHUB_SHA", plan)
        reuse = downstream[
            downstream.index("Carry forward verified participant inventory pair"):
            downstream.index("Build Participant Inventory")
        ]
        self.assertIn("validate-selection", reuse)
        self.assertIn("materialize-reuse-manifests", reuse)
        self.assertIn("--component participant_inventory", reuse)
        self.assertIn("--component participant_inventory_audit", reuse)
        self.assertIn("--asset participant_inventory.sqlite.gz", reuse)
        self.assertIn("--asset participant_inventory_audit.sqlite.gz", reuse)
        build = downstream[
            downstream.index("Build Participant Inventory"):
            downstream.index("Validate Participant Inventory pair")
        ]
        self.assertIn("steps.participant.outputs.mode == 'rebuild'", build)
        self.assertIn("--dependency-fingerprint", build)
        validation = downstream[
            downstream.index("Validate Participant Inventory pair"):
            downstream.index("Generate exact semantic change report")
        ]
        self.assertIn("tcia_participant_inventory.py validate", validation)
        self.assertIn("tcia_v2_audit.py validate", validation)

    def test_selective_release_is_projection_bound_and_fail_closed(self) -> None:
        source = SOURCE_WORKFLOW.read_text(encoding="utf-8")
        downstream = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("fetch-depth: 0", source)
        self.assertIn("scripts/tcia_selective_release.py plan", source)
        self.assertIn("force_full_build:", source)
        self.assertIn('cron: "17 2 * * *"', source)
        self.assertNotIn('cron: "17 19 * * *"', source)
        self.assertIn("daily authoritative-source refresh floor", source)
        self.assertIn("--force-full-reason \"operator requested all clinical downloads\"", source)
        self.assertIn("dist/tcia_selective_release_plan.json", source)
        source_upload = source[source.index("Upload validated V2 source inputs"):]
        self.assertIn("dist/tcia_selective_release_plan.json", source_upload)
        self.assertIn("validate-selection", source)
        self.assertIn("Carry forward verified source sidecars for fast release", source)
        self.assertIn("materialize-reuse-manifests", source)
        self.assertIn("if: steps.selective.outputs.mode == 'fast'", source)
        for marker in (
            "Build controlled-access metadata",
            "Prepare previous clinical metadata",
            "Build patient-level clinical metadata",
        ):
            block = source[source.index(marker):]
            self.assertIn("if: steps.selective.outputs.mode != 'fast'", block[:300])

        self.assertIn("scripts/tcia_selective_release.py verify", downstream)
        self.assertIn("previous-fast/tcia_metadata_v2_bundle_manifest.json", downstream)
        self.assertIn("Carry forward verified expensive components for fast release", downstream)
        self.assertIn("materialize-reuse-manifests", downstream)
        for marker in (
            "Download and verify the canonical non-DICOM geometry seed",
            "Materialize the lossless unified V2 assembly and checkpoint",
            "Build the direct IDC participant projection",
            "Build the runner-local V2 staging ledger",
            "Build public non-DICOM metadata",
            "Build Participant Inventory",
            "Generate exact semantic change report",
            "Build dataset-scoped release review queue",
            "Retain resumable V2 candidate before semantic gate",
            "Enforce exact semantic change explanations by replay",
        ):
            block = downstream[downstream.index(marker):]
            self.assertIn("if: steps.selective.outputs.mode != 'fast'", block[:300])

    def test_full_build_reclaims_only_verified_replaceable_baseline_archives(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        install_start = workflow.index("Install pinned producer dependencies")
        source_download = workflow.index(
            "Download validated V2 source inputs from the triggering run"
        )
        install_block = workflow[install_start:source_download]
        self.assertIn("python -m pip cache purge", install_block)

        baseline_start = workflow.index(
            "Capture and validate the unified V2 build baseline"
        )
        storage_start = workflow.index(
            "Check runner storage before unified assembly"
        )
        materialize_start = workflow.index(
            "Materialize the lossless unified V2 assembly and checkpoint"
        )
        baseline_block = workflow[baseline_start:storage_start]
        self.assertLess(
            baseline_block.index("validate-selection"),
            baseline_block.index("gzip -dc dist/public_non_dicom_metadata.sqlite.gz"),
        )
        self.assertLess(
            baseline_block.index("gzip -dc dist/participant_inventory.sqlite.gz"),
            baseline_block.index("rm -f"),
        )
        for archive in (
            "dist/public_non_dicom_metadata.sqlite.gz",
            "dist/public_non_dicom_audit.sqlite.gz",
        ):
            self.assertEqual(baseline_block.count(archive), 2)
        self.assertEqual(baseline_block.count("dist/participant_inventory.sqlite.gz"), 1)
        self.assertIn("participant_inventory_audit.sqlite.gz", baseline_block)
        cleanup = baseline_block[
            baseline_block.index("rm -f"):
            baseline_block.index("jq '.components.public_non_dicom'")
        ]
        self.assertNotIn("dist/tcia_snapshot.sqlite.gz", cleanup)
        self.assertNotIn("dist/clinical_metadata.sqlite.gz", cleanup)
        self.assertNotIn("dist/controlled_access_metadata.sqlite.gz", cleanup)
        self.assertNotIn("dist/tcia_correction_registry.sqlite.gz", cleanup)
        self.assertNotIn("dist/tcia_metadata_v2_bundle_manifest.json", cleanup)
        self.assertNotIn("dist/participant_inventory.sqlite.gz", cleanup)
        self.assertNotIn("dist/participant_inventory_audit.sqlite.gz", cleanup)

        storage_block = workflow[storage_start:materialize_start]
        self.assertIn('df -h "$GITHUB_WORKSPACE"', storage_block)
        self.assertIn("research_bytes=", storage_block)
        self.assertIn("audit_bytes=", storage_block)
        self.assertIn("required_kib=", storage_block)
        self.assertIn("Insufficient runner storage", storage_block)

    def test_workflow_run_uses_one_triggering_producer_sha_everywhere(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn(
            "PRODUCER_SHA: ${{ github.event.workflow_run.head_sha }}", workflow
        )
        self.assertIn('test "$(git rev-parse HEAD)" = "$PRODUCER_SHA"', workflow)
        self.assertIn('--producer-commit "$PRODUCER_SHA"', workflow)
        self.assertGreaterEqual(workflow.count('--target "$PRODUCER_SHA"'), 2)
        self.assertIn('-f sha="$PRODUCER_SHA"', workflow)
        self.assertNotIn("$GITHUB_SHA", workflow)

    def test_immutable_and_moving_tags_are_resolved_and_verified(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertGreaterEqual(workflow.count("resolve_tag_sha()"), 2)
        self.assertGreaterEqual(
            workflow.count('test "$(resolve_tag_sha "$tag")" = "$PRODUCER_SHA"'),
            2,
        )
        immutable = workflow[
            workflow.index("Publish immutable validated V2 release"):
            workflow.index("Update moving latest alias after immutable publication")
        ]
        self.assertRegex(
            immutable,
            re.compile(
                r"gh release create \"\$tag\".*?--target \"\$PRODUCER_SHA\"",
                re.DOTALL,
            ),
        )
        self.assertIn("upload_exact()", immutable)
        self.assertIn('for asset in "$publish_dir"/*', immutable)
        self.assertNotIn('gh release create "$tag" "$publish_dir"/*', immutable)

    def test_failed_late_release_can_resume_from_candidate_without_rebuilding(self) -> None:
        workflow = RESUME_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("candidate_run_id:", workflow)
        self.assertIn("producer_sha:", workflow)
        self.assertIn("name: tcia-metadata-v2-candidate", workflow)
        self.assertIn("--existing-report cache/reports/metadata_change_report_final.json", workflow)
        self.assertIn("Rebuild and validate only the bundle layer", workflow)
        self.assertIn("Attest resumed validated V2 bundle provenance", workflow)
        self.assertGreaterEqual(workflow.count("upload_exact()"), 2)
        self.assertNotIn("Build public non-DICOM metadata", workflow)
        self.assertNotIn("Build Participant Inventory", workflow)

    def test_moving_alias_has_validated_backup_and_failure_restoration(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        required = (
            'backup_dir="previous-v2-alias"',
            'gh release download "$tag" --dir "$backup_dir/assets"',
            '--manifest "$backup_dir/assets/tcia_metadata_v2_bundle_manifest.json"',
            "restore_alias()",
            "trap on_alias_error ERR",
            'sha="$old_tag_sha"',
            "V2 alias restoration failed",
            "trap - ERR",
        )
        for marker in required:
            with self.subTest(marker=marker):
                self.assertIn(marker, workflow)
        self.assertLess(
            workflow.index("trap on_alias_error ERR"),
            workflow.index('gh release upload "$tag" "${payload_assets[@]}" --clobber'),
        )

    def test_deployment_lag_report_skips_when_assembly_never_produced_manifest(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        marker = "Report published versus deployed fingerprint lag"
        block = workflow[workflow.index(marker):]
        guard = 'if [ ! -s "$manifest_path" ]; then'
        manifest_read = "json.load(open(sys.argv[1]))"
        self.assertIn('manifest_path="release-dist/tcia_metadata_v2_bundle_manifest.json"', block)
        self.assertIn(guard, block)
        self.assertIn("no release manifest was assembled", block)
        self.assertIn(manifest_read, block)
        self.assertLess(block.index(guard), block.index(manifest_read))

    def test_staging_cross_component_checks_use_validated_bundle_generation(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        staging_step = workflow.index("Build the runner-local V2 staging ledger")
        next_step = workflow.index(
            "Regenerate the complete web export set", staging_step
        )
        block = workflow[staging_step:next_step]
        self.assertIn(
            "--baseline-bundle-manifest dist/tcia_metadata_v2_bundle_manifest.json",
            block,
        )

    def test_semantic_baselines_survive_until_exact_change_gate(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        staging_step = workflow.index("Build the runner-local V2 staging ledger")
        semantic_step = workflow.index("Generate exact semantic change report")
        contract_tests = workflow.index("Run V2 contract tests", semantic_step)
        staging_block = workflow[staging_step:semantic_step]
        semantic_block = workflow[semantic_step:contract_tests]

        for baseline in (
            "cache/public_non_dicom_baseline.sqlite",
            "cache/participant_inventory_baseline.sqlite",
        ):
            with self.subTest(baseline=baseline):
                self.assertIn(baseline, semantic_block)
                self.assertNotIn(f"rm -f {baseline}", staging_block)
        self.assertLess(
            semantic_block.index("--fail-on-unexplained-high"),
            semantic_block.index("rm -f cache/public_non_dicom_baseline.sqlite"),
        )

    def test_unexplained_changes_are_exported_as_dataset_review_queue(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        queue_step = workflow.index("Build dataset-scoped release review queue")
        gate_step = workflow.index(
            "Enforce exact semantic change explanations by replay", queue_step
        )
        queue_block = workflow[queue_step:gate_step]
        self.assertIn("scripts/tcia_release_review_queue.py", queue_block)
        self.assertIn("--public-old cache/public_non_dicom_baseline.sqlite", queue_block)
        self.assertIn("--participant-old cache/participant_inventory_baseline.sqlite", queue_block)
        self.assertIn("cache/reports/release_review_queue.json", workflow)
        self.assertIn("cache/reports/release_review_queue.csv", workflow)

    def test_geometry_refresh_is_atomic_and_strictly_scoped_at_gate(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        build_step = workflow.index("Build public non-DICOM metadata")
        semantic_step = workflow.index("Generate exact semantic change report")
        block = workflow[build_step:semantic_step]
        build_command = block[:block.index("tcia_geometry_batch.py plan")]
        self.assertNotIn("--reset-geometry", build_command)
        self.assertIn("tcia_public_non_dicom_metadata.py import-geometry", block)
        semantic_block = workflow[semantic_step:]
        self.assertIn(
            "--geometry-refresh-report cache/reports/public_non_dicom_geometry_refresh.json",
            semantic_block,
        )

    def test_semantic_gate_is_checkpointed_and_replayable(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        report_step = workflow.index("Generate exact semantic change report")
        checkpoint_step = workflow.index(
            "Retain resumable V2 candidate before semantic gate"
        )
        enforcement_step = workflow.index(
            "Enforce exact semantic change explanations by replay"
        )
        contract_tests = workflow.index("Run V2 contract tests", enforcement_step)

        self.assertLess(report_step, checkpoint_step)
        self.assertLess(checkpoint_step, enforcement_step)
        checkpoint_block = workflow[checkpoint_step:enforcement_step]
        self.assertIn("dist/", checkpoint_block)
        self.assertIn("cache/tcia_correction_registry.sqlite", checkpoint_block)
        self.assertIn("cache/reports/metadata_change_report_final.json", checkpoint_block)
        enforcement_block = workflow[enforcement_step:contract_tests]
        self.assertIn(
            "--existing-report cache/reports/metadata_change_report_final.json",
            enforcement_block,
        )
        self.assertIn("--fail-on-unexplained-high", enforcement_block)


if __name__ == "__main__":
    unittest.main()
