"""Closed public V2 response contracts shared by REST and MCP."""

from __future__ import annotations

from typing import Annotated, TypeAlias, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue


JsonScalar: TypeAlias = str | int | float | bool | None
JsonObject: TypeAlias = dict[str, JsonValue]


SingleDatasetTypeFilter = Annotated[str, Field(
    description="collection or analysis_result. Legacy spellings such as Analysis Result are accepted."
)]
DatasetTypeFilter = Annotated[str, Field(
    description="both, collection, or analysis_result. Legacy spellings such as Analysis Result are accepted."
)]


class PublicModel(BaseModel):
    """Strict boundary model; additive data belongs in a named extension field."""

    model_config = ConfigDict(extra="forbid", strict=True)


class PageResponse(PublicModel):
    count: int = Field(ge=0)
    limit: int = Field(ge=1)
    has_more: bool
    truncated: bool
    next_cursor: str | None = None


class DatasetSummary(PublicModel):
    short_title: str | None = None
    title: str | None = None
    dataset_type: str | None = None
    doi: str | None = None
    tcia_page: str | None = None
    date_updated: str | None = None
    current_version_number: str | None = None
    license_status: str | None = None
    resolved_access_level: str | None = None
    current_download_count: int | None = None
    subjects: int | None = None
    data_categories: list[str] = Field(default_factory=list)
    download_data_types: list[str] = Field(default_factory=list)
    download_file_types: list[str] = Field(default_factory=list)
    external_resource_labels: list[str] = Field(default_factory=list)
    cancer_types: list[str] = Field(default_factory=list)
    cancer_locations: list[str] = Field(default_factory=list)
    species: list[str] = Field(default_factory=list)
    source_collections: list[str] = Field(default_factory=list)


class DataCiteDOISummary(PublicModel):
    doi: str
    tcia_short_name: str | None = None
    title: str | None = None
    creators: list[JsonObject] = Field(default_factory=list)
    publisher: str | None = None
    publication_year: str | None = None
    version: str | None = None
    resource_type: str | None = None
    resource_type_general: str | None = None
    url: str | None = None
    state: str | None = None
    created: str | None = None
    updated: str | None = None
    citation_count: int = Field(default=0, ge=0)
    view_count: int = Field(default=0, ge=0)
    download_count: int = Field(default=0, ge=0)
    reference_count: int = Field(default=0, ge=0)


class DataCiteDOIDetail(DataCiteDOISummary):
    citation_style: str
    formatted_citation: str
    metadata: JsonObject


class VerifiedPublication(PublicModel):
    rec_number: str
    ref_type: str | None = None
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    first_author: str | None = None
    journal: str | None = None
    year: str | None = None
    doi: str | None = None
    pmid: str | None = None
    accession_num: str | None = None
    keywords: list[str] = Field(default_factory=list)
    abstract: str | None = None
    notes: str | None = None
    linked_tcia_dataset_dois: list[str] = Field(default_factory=list)
    remote_database_name: str | None = None


class DatasetImpact(PublicModel):
    dataset_type: str | None = None
    short_title: str
    title: str | None = None
    doi: str | None = None
    tcia_page: str | None = None
    publisher: str | None = None
    publication_year: str | None = None
    version: str | None = None
    datacite_citation_count: int = Field(default=0, ge=0)
    datacite_view_count: int = Field(default=0, ge=0)
    datacite_download_count: int = Field(default=0, ge=0)
    datacite_reference_count: int = Field(default=0, ge=0)
    verified_analytical_publication_count: int = Field(default=0, ge=0)
    latest_verified_analytical_publication_year: str | None = None


class DatasetDetail(DatasetSummary):
    hidden: bool | None = None
    licenses: list[str] = Field(default_factory=list)
    access_level: str | None = None
    controlled_access: bool | None = None
    noncommercial_license: bool | None = None
    controlled_download_count: int | None = None
    noncontrolled_download_count: int | None = None
    data_types: list[str] = Field(default_factory=list)
    download_types: list[str] = Field(default_factory=list)
    external_resources: list[str] = Field(default_factory=list)
    has_tcia_clinical_download: bool | None = None
    has_external_clinical_resource: bool | None = None
    program: list[str] = Field(default_factory=list)
    summary: str | None = None
    abstract: str | None = None
    detailed_description: str | None = None
    controlled_access_policy_url: str | None = None


class Download(PublicModel):
    short_title: str | None = None
    dataset_title: str | None = None
    dataset_type: str | None = None
    download_id: str | None = None
    download_title: str | None = None
    download_url: str | None = None
    search_url: str | None = None
    download_types: list[str] = Field(default_factory=list)
    data_types: list[str] = Field(default_factory=list)
    file_types: list[str] = Field(default_factory=list)
    external_resources: list[str] = Field(default_factory=list)
    access_level: str | None = None
    controlled_access: bool | None = None
    noncommercial_license: bool | None = None
    license_label: str | None = None
    license_url: str | None = None
    requirements_label: str | None = None
    requirements_text: str | None = None
    requirements_url: str | None = None
    software_requirement: Literal["none", "tcia_data_retriever", "aspera", "unknown"] = "unknown"
    requirement_status: Literal["declared", "link_fallback", "unknown", "conflict"] = "unknown"
    download_method: Literal[
        "dicom_manifest", "tabular_manifest", "aspera_package", "direct_file", "unsupported"
    ] = "unsupported"
    download_size: str | None = None
    download_size_unit: str | None = None
    subjects: int | None = None
    studies: int | None = None
    series: int | None = None
    images: int | None = None
    controlled_access_policy_url: str | None = None
    route_system: str | None = None
    route_manifest_kind: str | None = None
    metadata_artifact_kind: str | None = None


class ParticipantClinicalMatch(PublicModel):
    has_patient_level_clinical_evidence: bool
    subject_id: str
    primary_diagnosis: str | None = None
    primary_site: str | None = None
    primary_diagnosis_is_inferred: bool | None = None
    primary_site_is_inferred: bool | None = None
    diagnosis_evidence_scope: str | None = None
    site_evidence_scope: str | None = None


class ParticipantClinicalQuery(PublicModel):
    diagnosis: str | None = None
    primary_site: str | None = None
    include_inferred: bool
    match_mode: Literal["case_insensitive_substring"]
    dataset_scope: Literal["Collection"]
    metadata_snapshot: str


class Participant(PublicModel):
    clinical_match: ParticipantClinicalMatch | None = None
    participant_key: str
    dataset_type: str
    short_title: str
    display_participant_id: str
    identity_scope: str | None = None
    within_dataset_identity_status: str | None = None
    identity_resolution_method: str | None = None
    cross_dataset_identity_status: str | None = None
    source_namespace_count: int | None = None
    source_namespaces: list[str] = Field(default_factory=list)
    inventory_rows: int | None = None
    has_open_data: int | None = None
    has_controlled_data: int | None = None
    has_public_dicom: int | None = None
    has_public_non_dicom: int | None = None
    has_clinical: int | None = None
    data_domains: list[str] = Field(default_factory=list)
    data_categories: list[str] = Field(default_factory=list)
    data_types: list[str] = Field(default_factory=list)
    modalities: list[str] = Field(default_factory=list)
    file_formats: list[str] = Field(default_factory=list)
    geometry_statuses: list[str] = Field(default_factory=list)
    geometry_checked_count: int | None = None
    geometry_regular_count: int | None = None
    geometry_not_regular_count: int | None = None
    geometry_not_checked_count: int | None = None
    managed_systems: list[str] = Field(default_factory=list)


class ParticipantIdentifier(PublicModel):
    participant_identifier_id: str | None = None
    participant_key: str
    dataset_type: str | None = None
    short_title: str | None = None
    display_participant_id: str | None = None
    managed_system: str | None = None
    identifier_namespace: str | None = None
    raw_identifier: str | None = None
    normalized_identifier: str | None = None
    link_evidence: str | None = None
    provenance_json: JsonObject = Field(default_factory=dict)


class Asset(PublicModel):
    participant_asset_id: str | None = None
    asset_id: str | None = None
    participant_key: str | None = None
    display_participant_id: str | None = None
    dataset_type: str | None = None
    short_title: str | None = None
    download_id: str | None = None
    download_row_id: int | None = None
    managed_system: str | None = None
    managed_systems: list[str] = Field(default_factory=list)
    source_system: str | None = None
    source_artifact: str | None = None
    source_version: str | None = None
    source_url: str | None = None
    imageUrl: str | None = None
    download_file_name: str | None = None
    download_representation: Literal["public_pathology_slide_copy"] | None = None
    download_access_basis: Literal["public_pathdb_file_inventory"] | None = None
    access_level: str | None = None
    access_route: str | None = None
    data_domain: str | None = None
    data_category: str | None = None
    data_type: str | None = None
    modality: str | None = None
    imaging_domain: str | None = None
    file_format: str | None = None
    media_kind: str | None = None
    object_role: str | None = None
    geometry_status: str | None = None
    geometry_checked_count: int | None = None
    geometry_regular_count: int | None = None
    geometry_not_regular_count: int | None = None
    geometry_not_checked_count: int | None = None
    geometry_source: str | None = None
    geometry_assessment_method: str | None = None
    geometry_assessment_source: str | None = None
    geometry_assessed_at_utc: str | None = None
    geometry_details_json: JsonObject | None = None
    file_name: str | None = None
    package_path: str | None = None
    asset_name: str | None = None
    asset_granularity: str | None = None
    subject_id: str | None = None
    subject_id_namespace: str | None = None
    participant_link_status: str | None = None
    container_format: str | None = None
    spatial_dimensionality: str | None = None
    temporal_dimensionality: str | None = None
    represented_file_count: int | None = None
    size_bytes: int | None = None
    checksum: str | None = None
    checksum_algorithm: str | None = None
    representation_provenance_class: str | None = None
    source_record_id: str | None = None
    study_count: int | None = None
    series_count: int | None = None
    file_count: int | None = None
    location_count: int | None = None
    participant_link_count: int | None = None
    known_size_bytes: int | None = None
    has_file_level_metadata: int | None = None
    detail_pointer: str | None = None
    inventory_status: str | None = None
    raw_values_json: JsonObject | None = None
    provenance_json: JsonObject = Field(default_factory=dict)
    quality_flag_json: JsonObject | None = None


class DatasetVersion(PublicModel):
    short_title: str | None = None
    title: str | None = None
    dataset_type: str | None = None
    doi: str | None = None
    tcia_page: str | None = None
    date_updated: str | None = None
    current_version_number: str | None = None
    subjects: int | None = None
    hidden: bool | None = None
    version_id: str | None = None
    version_slug: str | None = None
    version_post_title: str | None = None
    version_number: str | None = None
    version_date: str | None = None
    version_related_short_title: str | None = None
    match_method: str | None = None
    version_downloads: list[JsonObject] = Field(default_factory=list)
    version_text: str | None = None


class V1Release(PublicModel):
    short_title: str | None = None
    title: str | None = None
    dataset_type: str | None = None
    doi: str | None = None
    tcia_page: str | None = None
    date_updated: str | None = None
    current_version_number: str | None = None
    subjects: int | None = None
    hidden: bool | None = None
    v1_release_date: str | None = None
    v1_release_date_source: str | None = None
    version_id: str | None = None
    version_slug: str | None = None
    version_post_title: str | None = None
    version_related_short_title: str | None = None
    match_method: str | None = None


class ParticipantLinkIssue(PublicModel):
    current_disposition: str | None = None
    disposition_evidence_reference: str | None = None
    issue_id: str | None = None
    dataset_type: str | None = None
    short_title: str | None = None
    raw_identifier: str | None = None
    issue_code: str | None = None
    status: str | None = None
    description: str | None = None
    evidence_json: JsonObject = Field(default_factory=dict)


class UnlinkedDatasetAsset(PublicModel):
    dataset_asset_id: str | None = None
    dataset_type: str | None = None
    short_title: str | None = None
    managed_system: str | None = None
    access_level: str | None = None
    data_domain: str | None = None
    media_kind: str | None = None
    modality: str | None = None
    file_format: str | None = None
    object_role: str | None = None
    asset_count: int | None = None
    detail_pointer: str | None = None
    explanation: str | None = None
    provenance_json: JsonObject = Field(default_factory=dict)


class InventorySource(PublicModel):
    source_name: str
    present: int | None = None
    imported_rows: int | None = None
    source_sha256: str | None = None
    coverage_note: str | None = None


class ControlledDataset(PublicModel):
    dataset: DatasetSummary
    matching_downloads: list[Download]


class ControlledFile(PublicModel):
    short_title: str | None = None
    dataset_type: str | None = None
    title: str | None = None
    doi: str | None = None
    route_system: str | None = None
    download_id: str | None = None
    download_title: str | None = None
    access_level: str | None = None
    controlled_access_policy_url: str | None = None
    license_label: str | None = None
    drs_uri: str | None = None
    file_id: str | None = None
    file_name: str | None = None
    file_type: str | None = None
    file_format: str | None = None
    file_size_bytes: int | None = Field(default=None, description="Reported inventory size; may describe uncompressed DICOM series rather than ZIP payload bytes.")
    file_size_basis: Literal["series_metadata", "manifest_exact", "manifest_rounded", "unknown"] = "unknown"
    download_size_bytes: int | None = Field(default=None, ge=0, description="Exact manifest payload byte count only; null when unknown or rounded.")
    download_size_label: str | None = Field(default=None, description="Published manifest size label for display; may be rounded.")
    checksum: str | None = None
    checksum_algorithm: str | None = None
    study_name: str | None = None
    study_accession: str | None = None
    participant_id: str | None = None
    patient_id: str | None = None
    patient_sex: str | None = None
    diagnosis: str | None = None
    image_modality: str | None = None
    modality: str | None = None
    body_part_examined: str | None = None
    study_instance_uid: str | None = None
    series_instance_uid: str | None = None
    series_description: str | None = None
    manufacturer: str | None = None
    source_manifest_url: str | None = None
    source_metadata_url: str | None = None


class ClinicalDataset(PublicModel):
    short_title: str
    dataset_types: list[str]
    subjects: int | None = None
    all_source_subjects: int | None = None
    clinical_only_subjects: int | None = None
    subjects_with_conflicts: int | None = None
    subjects_with_inferred_diagnosis: int | None = None
    subjects_with_inferred_site: int | None = None
    source_kinds: list[str] = Field(default_factory=list)
    concepts: int | None = None


class ClinicalResolvedSource(PublicModel):
    source_kind: str | None = None
    source_id: str | None = None
    source_lineage: str | None = None
    priority: int | None = None
    evidence_scope: str | None = None
    is_inferred: bool | None = None


class ClinicalConflictValue(PublicModel):
    """A competing value with the source evidence retained by the producer."""

    value: str
    source_value: str | None = None
    source_kind: str | None = None
    source_id: str | None = None
    source_lineage: str | None = None
    priority: int | None = None


class ClinicalSubject(PublicModel):
    subject_key: str
    short_title: str
    subject_id: str
    source_kinds: list[str] = Field(default_factory=list)
    source_count: int | None = None
    conflict_count: int | None = None
    has_imaging: bool | None = None
    sex_at_birth: str | None = None
    race: str | None = None
    ethnicity: str | None = None
    age_at_diagnosis: str | None = None
    age_at_enrollment_years: str | None = None
    age_at_imaging_years: str | None = None
    age_at_treatment_years: str | None = None
    primary_diagnosis: str | None = None
    primary_site: str | None = None
    stage: str | None = None
    clinical_stage: str | None = None
    pathologic_stage: str | None = None
    grade: str | None = None
    vital_status: str | None = None
    days_to_death: str | None = None
    days_to_last_followup: str | None = None
    overall_survival_days: str | None = None
    progression_free_survival_days: str | None = None
    recurrence: str | None = None
    progression: str | None = None
    response: str | None = None
    screening_result: str | None = None
    primary_diagnosis_is_inferred: bool | None = None
    primary_site_is_inferred: bool | None = None
    resolved_values: dict[str, JsonScalar] = Field(default_factory=dict)
    resolved_sources: dict[str, ClinicalResolvedSource] = Field(default_factory=dict)
    conflicts: dict[str, list[ClinicalConflictValue | str]] = Field(default_factory=dict)


class ClinicalFact(PublicModel):
    short_title: str
    subject_id: str
    concept: str
    value_text: str | None = None
    value_resolved: str | None = None
    value_number: float | int | None = None
    unit: str | None = None
    source_kind: str | None = None
    source_priority: int | None = None
    source_url: str | None = None
    source_date: str | None = None
    original_column: str | None = None
    evidence_scope: str | None = None
    is_inferred: bool | None = None
    qc_excluded: bool | None = None
    qc_status: str | None = None
    provenance: JsonObject = Field(default_factory=dict)


class ClinicalConflict(PublicModel):
    short_title: str
    subject_id: str
    concept: str
    distinct_values: int | None = None
    values_seen: list[str] = Field(default_factory=list)
    source_kinds: list[str] = Field(default_factory=list)


class BundleProducer(PublicModel):
    commit: str | None = None
    repository: str | None = None
    skill_version: str | None = None


class BundleComponent(PublicModel):
    database_asset: str
    schema_version: str | int
    sqlite_sha256: str
    gzip_sha256: str | None = None
    manifest_asset: str | None = None
    source_manifest: str | None = None
    profile: str | None = None
    release_fingerprint: str | None = None
    storage_contract: str | JsonObject | None = None
    provenance: JsonObject | None = None


class BundleProfile(PublicModel):
    assets: list[str]
    depends_on: list[str] = Field(default_factory=list)


class BundleManifest(PublicModel):
    artifact: str
    schema_version: int
    release_channel: str | None = None
    release_tag: str | None = None
    release_contract: str | None = None
    release_fingerprint: str
    generated_at_utc: str | None = None
    producer: BundleProducer | None = None
    components: dict[str, BundleComponent]
    profiles: dict[str, BundleProfile]


class BundleInstall(PublicModel):
    artifact: str
    install_schema_version: int | None = None
    generation: str | None = None
    installed_assets: list[str]
    installed_profile: str
    release_fingerprint: str
    installed_at_utc: str | None = None
    release_channel: str | None = None
    release_tag: str | None = None


class Capabilities(PublicModel):
    participant_search: bool
    participant_summary: bool = False
    public_non_dicom_detail: bool
    controlled_access_detail: bool | None = None
    clinical_detail: bool | None = None
    audit_support: bool | None = None
    bundle_manifest: bool
    install_state: bool
    public_dicom_authority: str
    publication_authority: str
    datacite_metadata: bool
    verified_analytical_publications: bool


class DatasetSearchResponse(PageResponse):
    datasets: list[DatasetSummary]
    note: str


class DataCiteSearchResponse(PageResponse):
    dois: list[DataCiteDOISummary]
    metrics_note: str


class DataCiteDetailResponse(PublicModel):
    record: DataCiteDOIDetail
    provenance_note: str


class VerifiedPublicationsResponse(PageResponse):
    publications: list[VerifiedPublication]
    verification_note: str


class DatasetImpactResponse(PublicModel):
    impacts: list[DatasetImpact]
    verified_publications: list[VerifiedPublication]
    publication_limit: int = Field(ge=1)
    notes: list[str]


class DatasetDetailResponse(PublicModel):
    datasets: list[DatasetDetail]
    current_downloads: list[Download]
    related_analysis_results: list[DatasetSummary]
    caveats: list[str]


class DownloadsResponse(PageResponse):
    short_title: str
    downloads: list[Download]


class DownloadSoftware(PublicModel):
    label: str
    help_url: str
    instructions: str


class DownloadPlanScope(PublicModel):
    inventory_groups: int = Field(ge=0)
    selected_groups: int = Field(ge=0)
    download_ids: list[str] | None = None
    access_levels: list[str] | None = None


class DownloadPlanResponse(PublicModel):
    plan_version: Literal[1]
    short_title: str
    dataset_type: str
    downloads: list[Download]
    software: dict[str, DownloadSoftware]
    scope: DownloadPlanScope
    notes: list[str]


class ParticipantsResponse(PageResponse):
    clinical_query: ParticipantClinicalQuery | None = None
    participants: list[Participant]
    identity_scope: str
    public_dicom_detail_route: str


class AssetsResponse(PageResponse):
    assets: list[Asset]
    participant_key: str | None = None
    public_dicom_detail_route: str | None = None
    scope: str | None = None
    annotation_roles: list[str] = Field(default_factory=list)
    annotation_relationship_scope: str | None = None


class BundleResponse(PublicModel):
    v2_bundle_manifest_exists: bool
    v2_install_state_exists: bool
    count_policy: str
    v2_bundle: BundleManifest | None = None
    v2_bundle_error: str | None = None
    v2_install: BundleInstall | None = None
    v2_install_state_error: str | None = None
    v2_capabilities: Capabilities


class HealthResponse(PublicModel):
    status: str
    release_fingerprint: str | None = None
    release_tag: str | None = None
    installed_profile: str | None = None
    capabilities: Capabilities | None = None


class ParticipantDetailResponse(PublicModel):
    participant: Participant
    identifiers: list[ParticipantIdentifier]
    count: int = Field(ge=0)
    identity_scope: str


class CoverageResponse(PublicModel):
    short_title: str
    dataset_type: str | None = None
    participant_count: int = Field(ge=0)
    unlinked_dataset_assets: list[UnlinkedDatasetAsset]
    participant_link_issues: list[ParticipantLinkIssue]
    sources: list[InventorySource]
    coverage_complete: bool


class LinkIssuesResponse(PublicModel):
    participant_link_issues: list[ParticipantLinkIssue]
    count: int = Field(ge=0)
    limit: int = Field(ge=1)


class DatasetVersionsResponse(PublicModel):
    short_title: str
    available: bool
    versions: list[DatasetVersion]
    count: int = Field(ge=0)
    limit: int | None = Field(default=None, ge=1)
    note: str


class V1ReleasesResponse(PageResponse):
    available: bool
    v1_releases: list[V1Release]
    note: str


class AccessSummaryResponse(PublicModel):
    dataset: DatasetDetail
    download_groups: dict[str, list[Download]]
    controlled_access_policy_url: str
    notes: list[str]


class ControlledDatasetsResponse(PublicModel):
    datasets: list[ControlledDataset]
    count: int = Field(ge=0)
    limit: int = Field(ge=1)
    controlled_access_policy_url: str
    note: str


class ControlledFilesResponse(PublicModel):
    short_title: str
    files: list[ControlledFile]
    count: int = Field(ge=0)
    limit: int = Field(ge=1)
    controlled_access_policy_url: str
    warning: str


class DicomAnnotationsResponse(PublicModel):
    downloads: list[Download]
    count: int = Field(ge=0)
    limit: int = Field(ge=1)
    routing_note: str
    scope: str
    public_dicom_annotation_detail: dict[str, str]


class ClinicalDatasetsResponse(PublicModel):
    datasets: list[ClinicalDataset]
    count: int = Field(ge=0)
    limit: int = Field(ge=1)
    note: str


class ClinicalSubjectsResponse(PublicModel):
    short_title: str
    dataset_types: list[str]
    subjects: list[ClinicalSubject]
    count: int = Field(ge=0)
    limit: int = Field(ge=1)
    includes_clinical_only_subjects: bool
    identity_scope: str


class ClinicalFactsResponse(PublicModel):
    short_title: str
    dataset_types: list[str]
    facts: list[ClinicalFact]
    count: int = Field(ge=0)
    limit: int = Field(ge=1)
    note: str


class ClinicalConflictsResponse(PublicModel):
    short_title: str
    dataset_types: list[str]
    conflicts: list[ClinicalConflict]
    count: int = Field(ge=0)
    limit: int = Field(ge=1)
    note: str


class ProblemDetail(PublicModel):
    type: str
    title: str
    status: int
    detail: str
    code: str
    retryable: bool


class ParticipantSpeciesCount(PublicModel):
    subject_category: str
    species: str
    participant_count: int = Field(ge=0)


class ParticipantSummaryResponse(PublicModel):
    participant_count: int = Field(ge=0)
    human_participant_count: int = Field(ge=0)
    animal_participant_count: int = Field(ge=0)
    phantom_participant_count: int = Field(ge=0)
    benchmark_participant_count: int = Field(ge=0)
    unclassified_participant_count: int = Field(ge=0)
    dataset_count: int = Field(ge=0)
    datasets_with_participant_inventory: int = Field(ge=0)
    species_breakdown: list[ParticipantSpeciesCount]
    release_fingerprint: str
    count_basis: str
    notices: list[str]


class ParticipantPlanItem(Asset):
    participant_key: str
    participant_id: str
    dataset_type: str
    short_title: str
    provider: Literal['TCIA', 'IDC', 'NBIA']
    provider_version: str | None = None
    manifest_url: str | None = None
    manifest_sha256: str | None = None
    source_doi: str | None = None
    source_patient_id: str | None = None
    collection_id: str | None = None
    study_instance_uid: str | None = None
    series_instance_uid: str | None = Field(default=None, pattern=r'^[0-9]+(?:\.[0-9]+)+$')
    instance_count: int | None = Field(default=None, ge=0)
    license_label: str | None = None
    python_supported: bool
    download_method: Literal['dicom_manifest', 'direct_file']
    download_id: str
    download_representation: Literal['public_dicom_series', 'public_pathology_slide_copy'] | None = None


class ParticipantPlanCoverage(PublicModel):
    participant_key: str
    dataset_type: str
    short_title: str
    participant_id: str
    matching_items: int = Field(ge=0)
    downloadable_items: int = Field(ge=0)
    state: Literal['matched', 'no_matches', 'unresolved']


class ParticipantPlanIssue(PublicModel):
    participant_key: str
    short_title: str
    participant_id: str
    reason: str


class ImagingProviderVersion(PublicModel):
    idc_version: str
    idc_index_data_version: str
    api_version: str
    build: str | None = None


class ParticipantPlanScope(PublicModel):
    modality: str
    file_format: Literal['DICOM', 'non-DICOM']
    requested_participants: int = Field(ge=0)
    selected_items: int = Field(ge=0)
    metadata_snapshot: str | None = None
    access_levels: list[Literal['open']]
    scope_note: str


class ParticipantDownloadPlanResponse(PublicModel):
    plan_version: Literal[1]
    rows: list[ParticipantPlanItem]
    coverage: list[ParticipantPlanCoverage]
    unresolved: list[ParticipantPlanIssue]
    providers: dict[str, ImagingProviderVersion]
    scope: ParticipantPlanScope
    complete: bool


class FileLocator(PublicModel):
    id: str = Field(min_length=1, max_length=80)
    kind: Literal["drs_uri", "file_id", "series_instance_uid", "image_url"]
    value: str = Field(min_length=1, max_length=4096)


class FileDOIsRequest(PublicModel):
    locators: list[FileLocator] = Field(min_length=1, max_length=200)


class FileDOIMatch(PublicModel):
    dataset_type: str
    short_title: str
    title: str | None = None
    doi: str
    tcia_page: str | None = None
    source_artifact: Literal["controlled_access_metadata.sqlite", "public_non_dicom_metadata.sqlite"]
    match_basis: Literal["drs_uri", "file_id", "series_instance_uid", "image_url"]


class FileDOIResult(FileLocator):
    status: Literal["matched", "unmatched", "ambiguous", "unavailable"]
    matches: list[FileDOIMatch]
    truncated: bool = False
    detail: str | None = None


class FileDOIsResponse(PublicModel):
    results: list[FileDOIResult]
    count: int = Field(ge=0, le=200)
    release_fingerprint: str | None = None
    generated_at_utc: str | None = None
