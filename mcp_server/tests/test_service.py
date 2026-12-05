from __future__ import annotations

import ast
import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError
from fastapi.testclient import TestClient

from mcp_server.tcia_query_mcp.rest import create_app
from mcp_server.tcia_query_mcp.server import mcp

from mcp_server.tcia_query_mcp.models import (
    AccessSummaryResponse,
    AssetsResponse,
    Asset,
    BundleResponse,
    ClinicalConflictsResponse,
    ClinicalDatasetsResponse,
    ClinicalFactsResponse,
    ClinicalFact,
    ClinicalSubjectsResponse,
    ClinicalSubject,
    ControlledDatasetsResponse,
    ControlledFilesResponse,
    CoverageResponse,
    DataCiteDetailResponse,
    DataCiteSearchResponse,
    DatasetDetailResponse,
    DatasetImpactResponse,
    DatasetSearchResponse,
    DatasetVersionsResponse,
    DicomAnnotationsResponse,
    DownloadsResponse,
    LinkIssuesResponse,
    ParticipantDetailResponse,
    ParticipantsResponse,
    V1ReleasesResponse,
    VerifiedPublicationsResponse,
)
from mcp_server.tcia_query_mcp.service import (
    InvalidRequestError,
    NotFoundError,
    REQUIRED_PUBLIC_QUERY_OBJECTS,
    ServiceUnavailableError,
    TciaQueryService,
)


def q(value):
    return json.dumps(value)


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def create_base_snapshot(path: Path) -> None:
    with connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE snapshot_meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE agent_datasets (
                source TEXT, dataset_type TEXT, id TEXT, slug TEXT, short_title TEXT,
                title TEXT, doi TEXT, link TEXT, date_updated TEXT, current_version_number TEXT,
                hidden INTEGER, license_status TEXT, licenses TEXT, controlled_access INTEGER,
                noncommercial_license INTEGER, access_level TEXT, controlled_access_policy_url TEXT,
                subjects TEXT, data_types TEXT, download_types TEXT, download_data_types TEXT,
                download_file_types TEXT, external_resources TEXT, external_resource_labels TEXT,
                cancer_types TEXT, cancer_locations TEXT, species TEXT, program TEXT,
                has_tcia_clinical_download INTEGER, has_external_clinical_resource INTEGER,
                source_collections TEXT, summary TEXT, abstract TEXT, detailed_description TEXT
            );
            CREATE TABLE agent_dataset_access_summary (
                source TEXT, dataset_type TEXT, id TEXT, slug TEXT, short_title TEXT,
                title TEXT, doi TEXT, link TEXT, date_updated TEXT, current_version_number TEXT,
                hidden INTEGER, license_status TEXT, licenses TEXT, controlled_access INTEGER,
                noncommercial_license INTEGER, access_level TEXT, controlled_access_policy_url TEXT,
                subjects TEXT, data_types TEXT, download_types TEXT, download_data_types TEXT,
                download_file_types TEXT, external_resources TEXT, external_resource_labels TEXT,
                cancer_types TEXT, cancer_locations TEXT, species TEXT, program TEXT,
                has_tcia_clinical_download INTEGER, has_external_clinical_resource INTEGER,
                source_collections TEXT, summary TEXT, abstract TEXT, detailed_description TEXT,
                current_download_count INTEGER, controlled_download_count INTEGER,
                noncontrolled_download_count INTEGER, open_noncommercial_download_count INTEGER,
                controlled_download_titles TEXT, controlled_license_labels TEXT,
                controlled_download_ids TEXT, controlled_download_urls TEXT,
                resolved_access_level TEXT, resolved_controlled_access_policy_url TEXT
            );
            CREATE TABLE agent_current_downloads (
                download_row_id TEXT, parent_source TEXT, dataset_type TEXT, parent_id TEXT,
                parent_slug TEXT, short_title TEXT, title TEXT, hidden INTEGER,
                download_id TEXT, download_slug TEXT, download_title TEXT, download_url TEXT,
                download_metadata TEXT, search_url TEXT, date_updated TEXT, collection_status TEXT,
                description TEXT, license_label TEXT, license_url TEXT, requirements_label TEXT,
                requirements_url TEXT, requirements_text TEXT, download_size TEXT,
                download_size_unit TEXT, subjects TEXT, studies TEXT, series TEXT,
                images TEXT, download_types TEXT, data_types TEXT, file_types TEXT,
                external_resources TEXT, controlled_access INTEGER, noncommercial_license INTEGER,
                access_level TEXT, controlled_access_policy_url TEXT, raw_json TEXT
            );
            CREATE TABLE agent_dataset_versions (
                source TEXT, dataset_type TEXT, id TEXT, slug TEXT, short_title TEXT,
                title TEXT, doi TEXT, link TEXT, date_updated TEXT, current_version_number TEXT,
                subjects TEXT, hidden INTEGER, version_row_id TEXT, version_id TEXT,
                version_slug TEXT, version_post_title TEXT, version_number TEXT,
                version_date TEXT, version_related_short_title TEXT, match_method TEXT,
                version_downloads TEXT, version_text TEXT, version_normalized_json TEXT,
                version_raw_json TEXT
            );
            CREATE TABLE agent_dataset_v1_releases (
                source TEXT, dataset_type TEXT, id TEXT, slug TEXT, short_title TEXT,
                title TEXT, doi TEXT, link TEXT, date_updated TEXT, current_version_number TEXT,
                subjects TEXT, hidden INTEGER, v1_release_date TEXT,
                v1_release_date_source TEXT, version_id TEXT, version_slug TEXT,
                version_post_title TEXT, version_related_short_title TEXT, match_method TEXT
            );
            CREATE TABLE agent_datacite_dois (
                doi TEXT, tcia_short_name TEXT, title TEXT, creators TEXT, publisher TEXT,
                publication_year TEXT, version TEXT, resource_type TEXT,
                resource_type_general TEXT, state TEXT, created TEXT, updated TEXT, url TEXT,
                citation_count INTEGER, view_count INTEGER, download_count INTEGER,
                reference_count INTEGER, normalized_json TEXT, raw_json TEXT
            );
            CREATE TABLE agent_tcia_publications (
                rec_number TEXT, ref_type TEXT, title TEXT, authors TEXT, first_author TEXT,
                journal TEXT, year TEXT, doi TEXT, pmid TEXT, accession_num TEXT,
                keywords TEXT, abstract TEXT, notes TEXT, linked_tcia_dataset_dois TEXT,
                remote_database_name TEXT, raw_json TEXT
            );
            CREATE TABLE tcia_publication_dataset_dois (rec_number TEXT, dataset_doi TEXT);
            CREATE TABLE agent_dataset_impact (
                dataset_type TEXT, short_title TEXT, title TEXT, doi TEXT, tcia_page TEXT,
                publisher TEXT, publication_year TEXT, version TEXT,
                datacite_citation_count INTEGER, datacite_view_count INTEGER,
                datacite_download_count INTEGER, datacite_reference_count INTEGER,
                verified_analytical_publication_count INTEGER,
                latest_verified_analytical_publication_year TEXT
            );
            """
        )
        conn.execute("INSERT INTO snapshot_meta VALUES (?, ?)", ("schema_version", q(19)))
        dataset = (
            "collections",
            "Collection",
            "1",
            "tcga-brca",
            "TCGA-BRCA",
            "Breast cancer collection",
            "10.7937/test",
            "https://example.org/tcga-brca",
            "2026-01-02",
            "2",
            0,
            "Open (Creative Commons)",
            "CC BY 4.0",
            0,
            0,
            "open",
            "",
            100,
            "MR; CT",
            "Radiology Images",
            "MR; CT; SEG",
            "DICOM; CSV",
            "Clinical; Genomics",
            q(["Clinical", "Genomics"]),
            "Breast Cancer",
            "Breast",
            "Human",
            "TCGA",
            1,
            1,
            "",
            "Breast MRI and CT data",
            "",
            "",
        )
        conn.execute(
            """
            INSERT INTO agent_datasets VALUES (
              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
              ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            dataset,
        )
        conn.execute(
            """
            INSERT INTO agent_dataset_access_summary VALUES (
              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
              ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, 1, 0, '', '', '', '', 'open', ''
            )
            """,
            dataset,
        )
        conn.execute(
            "INSERT INTO agent_dataset_access_summary "
            "SELECT * FROM agent_dataset_access_summary WHERE short_title='TCGA-BRCA'"
        )
        conn.execute(
            "UPDATE agent_dataset_access_summary SET short_title='AAPM-RT-MAC', "
            "title='Controlled RT collection', id='2', slug='aapm-rt-mac', "
            "resolved_access_level='controlled', access_level='controlled', controlled_access=1, "
            "has_external_clinical_resource=0, external_resources='[]', "
            "external_resource_labels='[]' "
            "WHERE rowid=(SELECT max(rowid) FROM agent_dataset_access_summary)"
        )
        conn.execute(
            """
            INSERT INTO agent_current_downloads VALUES (
              'drow1', 'collections', 'Collection', '1', 'tcga-brca', 'TCGA-BRCA',
              'Breast cancer collection', 0, 'download-1', 'download-1',
              'DICOM images and SEG labels', 'https://example.org/download.csv', '',
              'https://example.org/search', '2026-01-02', '', 'SEG annotations',
              'Creative Commons Attribution 4.0', 'https://creativecommons.org/licenses/by/4.0/',
              '', '', '', '1', 'GB', 100, 10, 20, 2000,
              '["Radiology Images", "Image Annotations"]',
              '["MR", "SEG"]',
              '["DICOM", "CSV"]',
              '["Clinical"]',
              0, 0, 'open', '', '{}'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO agent_current_downloads VALUES (
              'drow0', 'collections', 'Collection', '0', 'aaa', 'AAA',
              'Plain CT collection', 0, 'download-0', 'download-0',
              'DICOM CT images', 'https://example.org/ct.csv', '',
              'https://example.org/ct-search', '2026-01-01', '', 'CT images',
              'Creative Commons Attribution 4.0', 'https://creativecommons.org/licenses/by/4.0/',
              '', '', '', '1', 'GB', 10, 1, 2, 200,
              '["Radiology Images"]', '["CT"]', '["DICOM"]', '[]',
              0, 0, 'open', '', '{}'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO agent_dataset_versions VALUES (
              'collections', 'Collection', '1', 'tcga-brca', 'TCGA-BRCA',
              'Breast cancer collection', '10.7937/test', 'https://example.org/tcga-brca',
              '2026-01-02', '2', 100, 0, 'vrow1', '101', 'tcga-brca-v1',
              'TCGA-BRCA Version 1', '1', '2025-05-01', 'TCGA-BRCA',
              'exact_short_title', '[]', 'Initial release', '{}', '{}'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO agent_dataset_v1_releases VALUES (
              'collections', 'Collection', '1', 'tcga-brca', 'TCGA-BRCA',
              'Breast cancer collection', '10.7937/test', 'https://example.org/tcga-brca',
              '2026-01-02', '2', 100, 0, '2025-05-01',
              'versions_endpoint_exact_short_title', '101', 'tcga-brca-v1',
              'TCGA-BRCA Version 1', 'TCGA-BRCA', 'exact_short_title'
            )
            """
        )
        datacite_metadata = {
            "doi": "10.7937/test",
            "tcia_short_name": "TCGA-BRCA",
            "title": "Breast cancer collection",
            "creators": [{"name": "Doe, Jane", "nameType": "Personal"}],
            "publisher": "The Cancer Imaging Archive",
            "publication_year": "2025",
            "version": "2",
            "types": {"resourceType": "Collection", "resourceTypeGeneral": "Dataset"},
            "url": "https://doi.org/10.7937/test",
            "citation_count": 5,
            "view_count": 10,
            "download_count": 20,
            "reference_count": 3,
        }
        conn.execute(
            "INSERT INTO agent_datacite_dois VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "10.7937/test", "TCGA-BRCA", "Breast cancer collection",
                q(datacite_metadata["creators"]), "The Cancer Imaging Archive", "2025", "2",
                "Collection", "Dataset", "findable", "2025-01-01", "2026-01-01",
                "https://doi.org/10.7937/test", 5, 10, 20, 3,
                q(datacite_metadata), q({"attributes": datacite_metadata}),
            ),
        )
        conn.execute(
            """INSERT INTO agent_tcia_publications VALUES
               ('42','Journal Article','Analyzing TCIA','["Doe, Jane"]','Doe, Jane',
                'Imaging Journal','2026','10.1000/article','123456','123456','["imaging"]',
                'Methods','Verified use','["10.7937/test"]','10.7937/test','{}')"""
        )
        conn.execute("INSERT INTO tcia_publication_dataset_dois VALUES ('42','10.7937/test')")
        conn.execute(
            """INSERT INTO agent_dataset_impact VALUES
               ('Collection','TCGA-BRCA','Breast cancer collection','10.7937/test',
                'https://example.org/tcga-brca','The Cancer Imaging Archive','2025','2',
                5,10,20,3,1,'2026')"""
        )


def create_controlled_db(path: Path) -> None:
    with connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE controlled_meta (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO controlled_meta VALUES ('schema_version', '5');
            CREATE TABLE agent_controlled_dataset_summary (
                short_title TEXT, dataset_type TEXT, title TEXT
            );
            CREATE TABLE agent_controlled_files (
                short_title TEXT, dataset_type TEXT, title TEXT, doi TEXT, route_system TEXT,
                download_id TEXT, download_title TEXT, access_level TEXT,
                controlled_access_policy_url TEXT, license_label TEXT, drs_uri TEXT,
                file_id TEXT, file_name TEXT, file_type TEXT, file_format TEXT,
                file_size_bytes INTEGER, study_name TEXT, study_accession TEXT,
                participant_id TEXT, patient_id TEXT, patient_sex TEXT, diagnosis TEXT,
                image_modality TEXT, modality TEXT, body_part_examined TEXT,
                study_instance_uid TEXT, series_instance_uid TEXT, series_description TEXT,
                manufacturer TEXT, source_manifest_url TEXT, source_metadata_url TEXT
            );
            INSERT INTO agent_controlled_dataset_summary VALUES
              ('AAPM-RT-MAC', 'Collection', 'Controlled RT collection');
            INSERT INTO agent_controlled_files VALUES (
              'AAPM-RT-MAC', 'Collection', 'Controlled RT collection', '10.7937/controlled',
              'ctdc', '99', 'CTDC manifest', 'controlled',
              'https://www.cancerimagingarchive.net/nih-controlled-data-access-policy/',
              'NIH Controlled Data Access', 'drs://nci-crdc.datacommons.io/file-1',
              'file-1', 'rtstruct.dcm', 'DICOM', 'DICOM', 1234, 'Study', 'phs002192',
              'P1', 'Patient1', 'F', 'diagnosis', 'RTSTRUCT', 'RTSTRUCT', 'HEAD',
              '1.2.3', '4.5.6', 'RTSTRUCT', 'Test', 'https://example.org/manifest.csv',
              'https://example.org/metadata.csv'
            );
            """
        )


def create_nifti_db(path: Path) -> None:
    with connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE harvest_meta (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO harvest_meta VALUES ('schema_version', '"test"');
            CREATE TABLE nifti_downloads (short_title TEXT);
            CREATE TABLE radiology_series (short_title TEXT);
            CREATE TABLE derived_objects (short_title TEXT);
            CREATE TABLE non_dicom_files (short_title TEXT);
            CREATE TABLE aspera_root_sums_inventory (short_title TEXT);
            CREATE TABLE agent_nifti_dataset_summary (
                parent_source TEXT, dataset_type TEXT, short_title TEXT, title TEXT,
                nifti_downloads INTEGER, nifti_files INTEGER, non_dicom_files INTEGER,
                sidecar_files INTEGER, package_metadata_files INTEGER,
                radiology_series_rows INTEGER, mr_files INTEGER, ct_files INTEGER,
                derived_radiology_rows INTEGER, derived_objects INTEGER,
                linked_derived_objects INTEGER, subject_ids INTEGER, study_ids INTEGER,
                series_ids INTEGER, download_ids TEXT, download_labels TEXT
            );
            CREATE TABLE agent_nifti_files (
                short_title TEXT, dataset_type TEXT, download_ids TEXT, download_id TEXT,
                file_name TEXT, package_path TEXT, subject_id TEXT, procedure_id TEXT,
                study_id TEXT, study_instance_uid TEXT, study_id_source TEXT, series_id TEXT,
                series_instance_uid TEXT, series_id_source TEXT, source_doi TEXT, modality TEXT,
                body_part_examined TEXT, study_date TEXT, series_date TEXT,
                study_description TEXT, series_description TEXT, series_number TEXT,
                manufacturer TEXT, manufacturer_model_name TEXT, software_versions TEXT,
                image_type TEXT, object_type TEXT, rows INTEGER, columns INTEGER,
                number_of_slices INTEGER, number_of_temporal_positions INTEGER,
                pixel_spacing_row_mm REAL, pixel_spacing_col_mm REAL,
                slice_thickness_mm REAL, spacing_between_slices_mm REAL,
                orientation_or_affine TEXT, is_phantom INTEGER, is_derived_object INTEGER,
                quality_flag_json TEXT
            );
            CREATE TABLE agent_nifti_derived_objects (
                derived_object_id TEXT, non_dicom_file_id TEXT, radiology_id TEXT,
                short_title TEXT, dataset_type TEXT, file_name TEXT, package_path TEXT,
                file_ext TEXT, source_nifti_volume_id TEXT,
                source_dicom_series_instance_uid TEXT, source_dicom_study_instance_uid TEXT,
                derived_object_type TEXT,
                segmentation_representation TEXT, segmentation_type TEXT, total_segments INTEGER,
                algorithm_type TEXT, algorithm_name TEXT, source_non_dicom_file_id TEXT,
                source_nifti_volume_file_name TEXT, source_nifti_volume_package_path TEXT,
                reference_role TEXT, inference_method TEXT, confidence TEXT, evidence_json TEXT
            );
            CREATE TABLE agent_nifti_characteristics (
                short_title TEXT, dataset_type TEXT, download_ids TEXT, subject_id TEXT,
                file_name TEXT, package_path TEXT, object_role TEXT,
                associated_imaging_modality TEXT, imaging_modality_relationship TEXT,
                study_id TEXT, study_id_source TEXT, study_date TEXT, series_date TEXT,
                series_id TEXT, series_description TEXT, file_metadata_sources TEXT,
                segmentation_representation TEXT, source_nifti_volume_file_name TEXT,
                source_nifti_volume_id TEXT, source_dataset_short_title TEXT,
                source_access_level TEXT, source_dicom_series_instance_uid TEXT,
                source_dicom_study_instance_uid TEXT,
                alternate_dicom_seg_series_instance_uid TEXT,
                alternate_dicom_seg_study_instance_uid TEXT,
                alternate_dicom_representation_count INTEGER,
                reference_inference_method TEXT, reference_confidence TEXT,
                source_reference_count INTEGER, classification_source TEXT,
                classification_confidence TEXT, wordpress_download_id TEXT,
                wordpress_download_types TEXT, wordpress_data_types TEXT,
                wordpress_file_types TEXT
            );
            CREATE TABLE agent_nifti_review_issues (
                review_issue_id TEXT, short_title TEXT, issue_code TEXT, severity TEXT,
                status TEXT, affected_files INTEGER, review_scope TEXT,
                description TEXT, evidence_json TEXT
            );
            CREATE TABLE package_files (
                short_title TEXT, download_id TEXT, download_title TEXT, package_path TEXT,
                file_name TEXT, file_ext TEXT, bytes INTEGER, checksum TEXT,
                checksum_algorithm TEXT, modified_time TEXT, is_metadata_candidate INTEGER
            );
            INSERT INTO agent_nifti_dataset_summary VALUES
              ('collections', 'Collection', 'BCBM-RadioGenomics', 'BCBM', 1, 2, 3, 1, 1, 2, 2, 0, 1, 1, 1, 2, 2, 2, '7', 'NIfTI package');
            INSERT INTO agent_nifti_files VALUES
              ('BCBM-RadioGenomics', 'Collection', '7', '7', 'image.nii.gz', 'sub/image.nii.gz',
               'S1', '', 'Study1', '1.2', 'source_metadata', 'Series1', '3.4',
               'source_metadata', '10.7937/nifti', 'MR', 'BRAIN', '', '', '', '',
               '', '', '', '', '', '', 10, 10, 20, 1, 1.0, 1.0, 2.0, 2.0, '', 0, 0, '{}');
            INSERT INTO agent_nifti_derived_objects VALUES
              ('derived-1', 'file-mask', 'rad-mask', 'BCBM-RadioGenomics', 'Collection',
               'mask.nii.gz', 'sub/mask.nii.gz', 'gz', 'rad-image', '', '',
               'segmentation', 'labelmap', 'tumor', 1, 'manual', 'test', 'file-image',
               'image.nii.gz', 'sub/image.nii.gz', 'source_image', 'filename', 'medium', '{}');
            INSERT INTO agent_nifti_characteristics VALUES
              ('BCBM-RadioGenomics', 'Collection', '7', 'S1', 'mask.nii.gz',
               'sub/mask.nii.gz', 'segmentation', 'MR',
               'associated_with_source_nifti_volume', 'Study1', 'source_metadata', '', '',
               'SeriesMask', 'Tumor mask', 'source_metadata', 'labelmap', 'image.nii.gz',
               'rad-image', 'BCBM-RadioGenomics', 'open', '', '', '', '', 0,
               'filename', 'medium', 1, 'dataset_review', 'high', '7',
               'Image Annotations', 'MR; Segmentation', 'NIfTI');
            INSERT INTO agent_nifti_review_issues VALUES
              ('review-1', 'BCBM-RadioGenomics', 'confirm_source', 'warning',
               'manual_review', 1, 'source_relationship', 'Confirm source volume.', '{}');
            INSERT INTO agent_nifti_review_issues VALUES
              ('review-2', 'BCBM-RadioGenomics', 'old_issue', 'info',
               'resolved', 1, 'inventory', 'Previously resolved.', '{}');
            INSERT INTO package_files VALUES
              ('BCBM-RadioGenomics', '7', 'NIfTI package', 'sub/image.nii.gz',
               'image.nii.gz', 'gz', 100, '', '', '', 0);
            """
        )


def create_pathology_db(path: Path) -> None:
    with connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE pathology_meta (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO pathology_meta VALUES ('schema_version', '"test"');
            CREATE TABLE pathology_downloads (short_title TEXT);
            CREATE TABLE pathology_package_files (short_title TEXT);
            CREATE TABLE pathology_file_objects (short_title TEXT);
            CREATE TABLE pathdb_slide_crosswalk (short_title TEXT);
            CREATE TABLE agent_pathology_dataset_summary (
                parent_source TEXT, dataset_type TEXT, short_title TEXT, download_records INTEGER,
                downloads_with_pathdb_collection INTEGER, pathdb_collection_slide_count INTEGER,
                pathdb_collection_patient_count INTEGER, open_noncommercial_downloads INTEGER,
                package_inventory_status TEXT, package_file_rows INTEGER, file_object_rows INTEGER,
                download_ids TEXT, download_titles TEXT
            );
            CREATE TABLE agent_pathology_downloads (
                short_title TEXT, dataset_type TEXT, title TEXT, download_id TEXT,
                download_label TEXT, download_title TEXT, download_url TEXT, search_url TEXT,
                download_types TEXT, data_types TEXT, file_types TEXT, external_resources TEXT,
                access_level TEXT, controlled_access INTEGER, noncommercial_license INTEGER,
                license_label TEXT, license_url TEXT, requirements_label TEXT,
                requirements_text TEXT, download_size TEXT, download_size_unit TEXT,
                subjects INTEGER, studies INTEGER, series INTEGER, images INTEGER
            );
            CREATE TABLE agent_pathology_package_files (
                short_title TEXT, dataset_type TEXT, download_id TEXT, download_label TEXT,
                download_title TEXT, source_url TEXT, package_path TEXT, file_name TEXT,
                file_ext TEXT, file_role TEXT, bytes INTEGER, checksum TEXT,
                checksum_algorithm TEXT, modified_time TEXT, inventory_source TEXT,
                inventory_status TEXT
            );
            CREATE TABLE agent_pathology_file_objects (
                short_title TEXT, dataset_type TEXT, download_id TEXT, file_name TEXT,
                file_ext TEXT, package_path TEXT, file_group_id TEXT, file_role TEXT,
                bytes INTEGER, checksum TEXT, checksum_algorithm TEXT, object_modality TEXT,
                image_format TEXT, is_wsi INTEGER, is_micrograph INTEGER, is_codex INTEGER,
                is_metadata INTEGER, source_table TEXT, source_row_id TEXT
            );
            CREATE TABLE pathology_disparities (
                short_title TEXT, disparity_type TEXT, severity TEXT, pathdb_collection TEXT,
                message TEXT, evidence_json TEXT
            );
            INSERT INTO agent_pathology_dataset_summary VALUES
              ('collections', 'Collection', 'CPTAC-STAD', 1, 1, 10, 5, 0,
               'normalized_file_rows_available', 2, 2, '8', 'Aspera package');
            INSERT INTO agent_pathology_downloads VALUES
              ('CPTAC-STAD', 'Collection', 'CPTAC STAD', '8', 'Aspera package',
               'Aspera package', 'https://example.org/faspex', '', '["Pathology Images"]',
               '["Whole Slide Image"]', '["SVS"]', '[]', 'open', 0, 0, 'CC BY 4.0',
               '', '', '', '10', 'GB', 5, 0, 0, 0);
            INSERT INTO agent_pathology_package_files VALUES
              ('CPTAC-STAD', 'Collection', '8', 'Aspera package', 'Aspera package',
               'https://example.org/faspex', 'slide.svs', 'slide.svs', 'svs', 'wsi',
               200, '', '', '', 'aspera', 'ok');
            INSERT INTO agent_pathology_file_objects VALUES
              ('CPTAC-STAD', 'Collection', '8', 'slide.svs', 'svs', 'slide.svs',
               'g1', 'wsi', 200, '', '', 'SM', 'SVS', 1, 0, 0, 0, 'package', 'row1');
            INSERT INTO pathology_disparities VALUES
              ('CPTAC-STAD', 'package_without_pathdb', 'info', 'CPTAC-STAD',
               'test message', '{}');
            """
        )


def create_clinical_db(path: Path) -> None:
    with connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE clinical_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO clinical_meta VALUES ('schema_version', '13');

            CREATE TABLE agent_clinical_dataset_summary (
              short_title TEXT, subjects INTEGER, all_source_subjects INTEGER,
              clinical_only_subjects INTEGER, subjects_with_conflicts INTEGER,
              subjects_with_inferred_diagnosis INTEGER, subjects_with_inferred_site INTEGER,
              source_kinds TEXT, concepts INTEGER
            );
            INSERT INTO agent_clinical_dataset_summary VALUES
              ('TCGA-BRCA', 1, 2, 1, 1, 0, 0,
               'idc_clinical,tcia_clinical_download', 2);

            CREATE TABLE agent_clinical_subjects (
              subject_key TEXT, short_title TEXT, subject_id TEXT, source_kinds TEXT,
              source_count INTEGER, conflict_count INTEGER, has_imaging INTEGER,
              sex_at_birth TEXT, race TEXT, ethnicity TEXT, age_at_diagnosis TEXT,
              age_at_enrollment_years TEXT, age_at_imaging_years TEXT,
              primary_diagnosis TEXT, primary_site TEXT, stage TEXT, grade TEXT,
              vital_status TEXT, days_to_death TEXT, days_to_last_followup TEXT,
              overall_survival_days TEXT, progression_free_survival_days TEXT,
              recurrence TEXT, progression TEXT, response TEXT, screening_result TEXT,
              primary_diagnosis_is_inferred INTEGER, primary_site_is_inferred INTEGER,
              resolved_values_json TEXT, resolved_sources_json TEXT, conflicts_json TEXT
            );
            INSERT INTO agent_clinical_subjects VALUES
              ('tcgabrcca:brca-1', 'TCGA-BRCA', 'BRCA-1', '["idc_clinical","tcia_clinical_download"]',
               2, 1, 1, 'Female', 'White', NULL, '55', NULL, NULL,
               'Breast Cancer', 'Breast', NULL, NULL, 'Alive', NULL, '800', '800', NULL,
               NULL, NULL, 'pCR', NULL, 0, 0,
               '{"primary_diagnosis":"Breast Cancer","response":"pCR"}',
               '{"response":{"source_kind":"tcia_clinical_download","priority":400}}',
               '{"response":["Yes","pCR"]}');
            CREATE TABLE agent_clinical_all_subjects AS SELECT * FROM agent_clinical_subjects;
            INSERT INTO agent_clinical_all_subjects VALUES
              ('tcgabrcca:brca-2', 'TCGA-BRCA', 'BRCA-2', '["tcia_clinical_download"]',
               1, 0, 0, 'Female', NULL, NULL, NULL, NULL, NULL,
               'Breast Cancer', 'Breast', NULL, NULL, NULL, NULL, NULL, NULL, NULL,
               NULL, NULL, NULL, NULL, 0, 0,
               '{"primary_diagnosis":"Breast Cancer"}', '{}', '{}');
            ALTER TABLE agent_clinical_subjects ADD COLUMN age_at_treatment_years TEXT;
            ALTER TABLE agent_clinical_all_subjects ADD COLUMN age_at_treatment_years TEXT;
            UPDATE agent_clinical_subjects SET age_at_treatment_years='54';

            CREATE TABLE agent_clinical_facts (
              short_title TEXT, subject_id TEXT, concept TEXT, value_text TEXT,
              value_number REAL, unit TEXT, source_kind TEXT, source_priority INTEGER,
              source_url TEXT, source_date TEXT, original_column TEXT,
              evidence_scope TEXT, is_inferred INTEGER, provenance_json TEXT
            );
            INSERT INTO agent_clinical_facts VALUES
              ('TCGA-BRCA', 'BRCA-1', 'response', 'pCR', NULL, NULL,
               'tcia_clinical_download', 400, 'https://example.org/clinical.csv',
               '2026-01-01', 'pcr', 'patient', 0, '{"row_number":2}'),
              ('TCGA-BRCA', 'BRCA-1', 'response', 'Yes', NULL, NULL,
               'idc_clinical', 300, 'https://example.org/idc', 'v24',
               'response', 'patient', 0, '{"row_number":2}');
            ALTER TABLE agent_clinical_facts ADD COLUMN value_resolved TEXT;
            ALTER TABLE agent_clinical_facts ADD COLUMN qc_excluded INTEGER;
            ALTER TABLE agent_clinical_facts ADD COLUMN qc_status TEXT;
            UPDATE agent_clinical_facts SET value_resolved=value_text,
                qc_excluded=0, qc_status='accepted';

            CREATE TABLE agent_clinical_conflicts (
              short_title TEXT, subject_id TEXT, concept TEXT, distinct_values INTEGER,
              values_seen TEXT, source_kinds TEXT
            );
            INSERT INTO agent_clinical_conflicts VALUES
              ('TCGA-BRCA', 'BRCA-1', 'response', 2, 'Yes,pCR',
               'idc_clinical,tcia_clinical_download');
            """
        )


def create_participant_db(path: Path) -> None:
    with connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE participant_inventory_meta (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO participant_inventory_meta VALUES ('schema_version', '6');
            CREATE TABLE participants (
                participant_key TEXT PRIMARY KEY, dataset_type TEXT, short_title TEXT,
                display_participant_id TEXT, identity_scope TEXT,
                within_dataset_identity_status TEXT, identity_resolution_method TEXT,
                cross_dataset_identity_status TEXT
            );
            INSERT INTO participants VALUES (
                'participant-1', 'Collection', 'TCGA-BRCA', 'BRCA-1', 'dataset_scoped',
                'resolved', 'source_identifier', 'not_asserted'
            ), (
                'participant-2', 'Collection', 'TCGA-BRCA', 'BRCA-2', 'dataset_scoped',
                'resolved', 'source_identifier', 'not_asserted'
            );
            CREATE TABLE participant_identifiers (
                participant_identifier_id TEXT PRIMARY KEY, participant_key TEXT,
                managed_system TEXT, identifier_namespace TEXT, raw_identifier TEXT,
                normalized_identifier TEXT, link_evidence TEXT, provenance_json TEXT
            );
            CREATE INDEX idx_test_identifiers_participant
                ON participant_identifiers(participant_key);
            INSERT INTO participant_identifiers VALUES
              ('identifier-1', 'participant-1', 'tcia_wordpress', 'tcia_subject_id',
               'BRCA-1', 'BRCA-1', 'source_identifier', '{}'),
              ('identifier-2', 'participant-1', 'crdc_idc', 'idc_patient_id',
               'brca-1', 'BRCA-1', 'casefolded_identifier_same_tcia_dataset', '{}');
            CREATE TABLE participant_assets (
                participant_asset_id TEXT PRIMARY KEY, participant_key TEXT,
                managed_system TEXT, source_artifact TEXT, access_level TEXT,
                data_domain TEXT, media_kind TEXT, modality TEXT, file_format TEXT,
                object_role TEXT, study_count INTEGER, series_count INTEGER,
                file_count INTEGER, known_size_bytes INTEGER,
                has_file_level_metadata INTEGER, detail_pointer TEXT, access_route TEXT,
                inventory_status TEXT, source_version TEXT, provenance_json TEXT
            );
            CREATE INDEX idx_test_assets_participant ON participant_assets(participant_key);
            INSERT INTO participant_assets VALUES
              ('base-asset-1', 'participant-1', 'crdc_idc', 'idc_metadata', 'open',
               'radiology', 'volume', 'MR', 'DICOM', 'source_image', 1, 2, 20,
               1000, 1, 'idc', 'https://example.org/idc', 'known', 'v24', '{}'),
              ('base-asset-2', 'participant-1', 'tcia_aspera',
               'public_non_dicom_metadata', 'open', 'radiology', 'volume', 'CT;SEG;SR',
               'NIfTI', 'source_image', 1, 1, 1, 500, 1, 'public_non_dicom',
               'https://example.org/nifti', 'known', 'v2', '{}'),
              ('base-asset-3', 'participant-1', 'tcia_wordpress',
               'clinical_metadata', 'controlled', 'clinical', 'table', NULL, 'CSV',
               'clinical_data', NULL, NULL, 1, 50, 1, 'clinical',
               'https://example.org/clinical', 'known', 'v2', '{}');
            CREATE TABLE agent_participant_search (
                participant_key TEXT, dataset_type TEXT, short_title TEXT,
                display_participant_id TEXT, source_namespace_count INTEGER,
                source_namespaces TEXT, inventory_rows INTEGER, has_open_data INTEGER,
                has_controlled_data INTEGER, has_public_dicom INTEGER,
                has_public_non_dicom INTEGER, has_clinical INTEGER, data_domains TEXT,
                modalities TEXT, file_formats TEXT, managed_systems TEXT
            );
            INSERT INTO agent_participant_search VALUES (
                'participant-1', 'Collection', 'TCGA-BRCA', 'BRCA-1', 2,
                'tcia_subject_id,idc_patient_id', 3, 1, 1, 1, 1, 1,
                'radiology,clinical', 'MR,CT', 'DICOM,NIfTI', 'tcia_wordpress,crdc_idc'
            );
            CREATE TABLE agent_participant_identifiers (
                participant_identifier_id TEXT, participant_key TEXT, managed_system TEXT,
                identifier_namespace TEXT, raw_identifier TEXT, normalized_identifier TEXT,
                link_evidence TEXT, provenance_json TEXT, dataset_type TEXT,
                short_title TEXT, display_participant_id TEXT
            );
            INSERT INTO agent_participant_identifiers VALUES (
                'identifier-1', 'participant-1', 'tcia_wordpress', 'tcia_subject_id',
                'BRCA-1', 'BRCA-1', 'source_identifier', '{}',
                'Collection', 'TCGA-BRCA', 'BRCA-1'
            );
            CREATE TABLE agent_participant_assets (
                participant_asset_id TEXT, participant_key TEXT, managed_system TEXT,
                source_artifact TEXT, access_level TEXT, data_domain TEXT, media_kind TEXT,
                modality TEXT, file_format TEXT, object_role TEXT, study_count INTEGER,
                series_count INTEGER, file_count INTEGER, known_size_bytes INTEGER,
                has_file_level_metadata INTEGER, detail_pointer TEXT, access_route TEXT,
                inventory_status TEXT, source_version TEXT, provenance_json TEXT,
                dataset_type TEXT, short_title TEXT, display_participant_id TEXT
            );
            INSERT INTO agent_participant_assets VALUES (
                'asset-1', 'participant-1', 'crdc_idc', 'idc_metadata', 'open',
                'radiology', 'volume', 'MR', 'DICOM', 'source_image', 1, 2, 20,
                1000, 1, 'idc', 'https://example.org/idc', 'known', 'v24', '{}',
                'Collection', 'TCGA-BRCA', 'BRCA-1'
            );
            ALTER TABLE agent_participant_assets ADD COLUMN geometry_checked_count INTEGER;
            ALTER TABLE agent_participant_assets ADD COLUMN geometry_regular_count INTEGER;
            ALTER TABLE agent_participant_assets ADD COLUMN geometry_not_regular_count INTEGER;
            ALTER TABLE agent_participant_assets ADD COLUMN geometry_not_checked_count INTEGER;
            ALTER TABLE agent_participant_assets ADD COLUMN geometry_source TEXT;
            UPDATE agent_participant_assets SET geometry_checked_count=2,
                geometry_regular_count=2, geometry_not_regular_count=0,
                geometry_not_checked_count=0, geometry_source='v2_geometry';
            CREATE TABLE agent_dataset_assets_without_participant_crosswalk (
                dataset_asset_id TEXT, dataset_type TEXT, short_title TEXT,
                managed_system TEXT, access_level TEXT, data_domain TEXT, media_kind TEXT,
                modality TEXT, file_format TEXT, object_role TEXT, asset_count INTEGER,
                explanation TEXT, detail_pointer TEXT, provenance_json TEXT
            );
            INSERT INTO agent_dataset_assets_without_participant_crosswalk VALUES (
                'unlinked-1', 'Collection', 'TCGA-BRCA', 'tcia_aspera', 'open',
                'radiology', 'volume', 'MR', 'MHA', 'source_image', 2,
                'No participant crosswalk.', 'public_non_dicom', '{}'
            );
            CREATE TABLE agent_participant_link_issues (
                issue_id TEXT, dataset_type TEXT, short_title TEXT, raw_identifier TEXT,
                issue_code TEXT, status TEXT, description TEXT, evidence_json TEXT
            );
            INSERT INTO agent_participant_link_issues VALUES (
                'issue-1', 'Collection', 'TCGA-BRCA', '', 'missing_crosswalk',
                'review_required', 'Participant mapping is unavailable.', '{}'
            );
            CREATE TABLE participant_inventory_sources (
                source_name TEXT, source_path TEXT, present INTEGER, source_sha256 TEXT,
                imported_rows INTEGER, coverage_note TEXT
            );
            INSERT INTO participant_inventory_sources VALUES (
                'public_non_dicom_metadata', '/tmp/public.sqlite', 1, 'abc', 1,
                'Participant-linked rows imported.'
            );
            """
        )


def create_public_non_dicom_db(path: Path) -> None:
    with connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE artifact_meta (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO artifact_meta VALUES ('schema_version', '7');
            CREATE TABLE agent_public_non_dicom_dataset_summary (short_title TEXT);
            INSERT INTO agent_public_non_dicom_dataset_summary VALUES ('TCGA-BRCA');
            CREATE TABLE agent_public_non_dicom_assets (
                asset_id TEXT, dataset_type TEXT, short_title TEXT, subject_id TEXT,
                asset_name TEXT, asset_granularity TEXT, download_id TEXT,
                file_name TEXT, package_path TEXT, file_format TEXT, media_kind TEXT,
                imaging_domain TEXT, modality TEXT, object_role TEXT, source_system TEXT,
                source_url TEXT, participant_link_count INTEGER, location_count INTEGER,
                managed_systems TEXT
            );
            INSERT INTO agent_public_non_dicom_assets VALUES (
                'pnd-1', 'Collection', 'TCGA-BRCA', 'BRCA-1', 'volume', 'file',
                '7', 'image.nii.gz', 'BRCA-1/image.nii.gz', 'NIfTI', 'volume',
                'radiology', 'MR', 'source_image', 'tcia_aspera',
                'https://example.org/package', 1, 1, 'tcia_aspera'
            );
            INSERT INTO agent_public_non_dicom_assets VALUES (
                'pnd-2', 'Collection', 'TCGA-BRCA', 'BRCA-1', 'tumor mask', 'file',
                '7', 'tumor-mask.png', 'BRCA-1/tumor-mask.png', 'PNG', 'label_map',
                'radiology', 'MR', 'segmentation', 'tcia_aspera',
                'https://example.org/package', 1, 1, 'tcia_aspera'
            );
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN download_row_id INTEGER;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN subject_id_namespace TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN participant_link_status TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN container_format TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN spatial_dimensionality TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN temporal_dimensionality TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN geometry_assessment_method TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN geometry_assessment_source TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN geometry_assessed_at_utc TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN geometry_details_json TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN represented_file_count INTEGER;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN size_bytes INTEGER;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN checksum TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN checksum_algorithm TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN representation_provenance_class TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN source_record_id TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN raw_values_json TEXT;
            ALTER TABLE agent_public_non_dicom_assets ADD COLUMN quality_flag_json TEXT;
            UPDATE agent_public_non_dicom_assets SET download_row_id=7,
                subject_id_namespace='tcia_subject_id', participant_link_status='linked',
                container_format='gzip', spatial_dimensionality='3d',
                temporal_dimensionality='static', geometry_assessment_method='header',
                geometry_assessment_source='v2_geometry',
                geometry_assessed_at_utc='2026-10-14T00:00:00Z',
                geometry_details_json='{}', represented_file_count=1,
                size_bytes=100, checksum='abc', checksum_algorithm='sha256',
                representation_provenance_class='submitted_original',
                source_record_id='source-1', raw_values_json='{}', quality_flag_json='{}';
            CREATE TABLE agent_public_non_dicom_asset_participants (
                asset_id TEXT, subject_id TEXT
            );
            INSERT INTO agent_public_non_dicom_asset_participants VALUES ('pnd-1', 'BRCA-1');
            INSERT INTO agent_public_non_dicom_asset_participants VALUES ('pnd-2', 'BRCA-1');
            CREATE TABLE agent_public_non_dicom_review_issues (issue_id TEXT);
            """
        )


class TciaQueryServiceTests(unittest.TestCase):
    def install_curated_fixture(self):
        with connect(self.participants) as conn:
            conn.executescript("""
                CREATE TABLE participant_groups (participant_group_id TEXT PRIMARY KEY,
                    subject_category TEXT,species TEXT,membership_count INTEGER);
                CREATE TABLE participant_group_members (participant_key TEXT PRIMARY KEY,participant_group_id TEXT);
                INSERT INTO participant_groups VALUES ('shared','human','Human',2),('other','human','Human',1);
                INSERT INTO participants VALUES ('derived','Analysis Result','Derived','1','dataset_scoped','single_namespace','source_identifier','not_asserted');
                INSERT INTO participant_group_members VALUES ('participant-1','shared'),('participant-2','other'),('derived','shared');
                CREATE VIEW agent_participant_group_members AS
                SELECT m.*,p.dataset_type,p.short_title,p.display_participant_id,g.subject_category,g.species
                FROM participant_group_members m JOIN participants p USING(participant_key)
                JOIN participant_groups g USING(participant_group_id);
            """)

        with connect(self.snapshot) as conn:
            conn.execute("CREATE TEMP TABLE selected AS SELECT * FROM agent_dataset_access_summary WHERE short_title='TCGA-BRCA' LIMIT 1")
            conn.execute("UPDATE selected SET short_title='Derived',dataset_type='Analysis Result'")
            conn.execute("INSERT INTO agent_dataset_access_summary SELECT * FROM selected")

    def test_curated_summary_counts_groups_and_omits_audit_details(self):
        self.install_curated_fixture()
        result=self.service.get_participant_summary(short_titles=['TCGA-BRCA'])
        from mcp_server.tcia_query_mcp.models import ParticipantSummaryResponse
        ParticipantSummaryResponse.model_validate(result)
        self.assertEqual(result['participant_count'],2)
        self.assertEqual(result['human_participant_count'],2)
        self.assertEqual(result['dataset_count'],1)
        self.assertEqual(result['notices'],[])
        self.assertNotIn('participant_link_issues',result)
        self.assertEqual(self.service.get_participant_summary(short_titles=['Derived'])['participant_count'],1)
        self.assertEqual(self.service.get_participant_summary(short_titles=['TCGA-BRCA','Derived'])['participant_count'],2)
        response=TestClient(create_app(self.service)).post('/v2/participants/summary',json={'short_titles':['TCGA-BRCA']})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json(),result)

        async def run():
            with patch("mcp_server.tcia_query_mcp.server.service", return_value=self.service):
                return await mcp.call_tool("get_participant_summary", {"short_titles": ["TCGA-BRCA"]})
        rpc = asyncio.run(run())
        self.assertFalse(rpc.is_error)
        self.assertEqual(rpc.structured_content, result)

    def test_curated_capability_tracks_installed_schema_and_readiness_checks_objects(self):
        self.assertFalse(self.service.bundle_info()['v2_capabilities']['participant_summary'])
        manifest=json.loads(self.bundle_manifest.read_text())
        manifest['components']['participant_inventory']['schema_version']=10
        self.bundle_manifest.write_text(json.dumps(manifest))
        with connect(self.participants) as conn:
            conn.execute("UPDATE participant_inventory_meta SET value='10' WHERE key='schema_version'")
        self.assertTrue(self.service.bundle_info()['v2_capabilities']['participant_summary'])
        # A claimed schema 10 without the curated tables cannot be ready.
        with self.assertRaises(ServiceUnavailableError):
            self.service.readiness_info()


    def test_curated_summary_requires_curated_artifact_and_valid_selection(self):
        with self.assertRaises(ServiceUnavailableError):self.service.get_participant_summary()
        self.install_curated_fixture()
        with self.assertRaises(InvalidRequestError):self.service.get_participant_summary(short_titles=[])
        with self.assertRaises(InvalidRequestError):self.service.get_participant_summary(dataset_type='unknown')
        with self.assertRaises(NotFoundError):self.service.get_participant_summary(short_titles=['UNKNOWN'])
        with self.assertRaises(NotFoundError):self.service.get_participant_summary(short_titles=['TCGA-BRCA'],dataset_type='Analysis Result')

    def test_staff_issue_dispositions_are_separate_from_source_status(self):
        with connect(self.participants) as conn:
            conn.executescript("""
                CREATE TABLE participant_issue_dispositions (
                    issue_id TEXT PRIMARY KEY, source_status TEXT, disposition TEXT, evidence_reference TEXT);
                INSERT INTO participant_issue_dispositions VALUES (
                    'issue-1','review_required','explained_annotation_only','reviewed.json');
            """)
        result = self.service.find_participant_link_issues(statuses=['review_required'])
        LinkIssuesResponse.model_validate(result)
        issue = result['participant_link_issues'][0]
        self.assertEqual(issue['status'], 'review_required')
        self.assertEqual(issue['current_disposition'], 'explained_annotation_only')
        coverage = self.service.get_dataset_participant_coverage('TCGA-BRCA')
        CoverageResponse.model_validate(coverage)
        self.assertEqual(coverage['participant_link_issues'][0]['current_disposition'], 'explained_annotation_only')
        self.assertFalse(coverage['coverage_complete'])

    def test_curated_summary_filters_hidden_members_and_reports_missing_inventory(self):
        self.install_curated_fixture()
        # A hidden group's membership must not contribute, even if the group is present.
        with connect(self.participants) as conn:
            conn.execute("INSERT INTO participant_groups VALUES ('hidden','animal','Mouse',1)")
            conn.execute("INSERT INTO participants VALUES ('hidden','Collection','HIDDEN','1','dataset_scoped','single_namespace','source_identifier','not_asserted')")
            conn.execute("INSERT INTO participant_group_members VALUES ('hidden','hidden')")
        result=self.service.get_participant_summary()
        self.assertEqual(result['participant_count'],2)
        self.assertEqual(result['animal_participant_count'],0)
        self.assertGreater(result['dataset_count'],result['datasets_with_participant_inventory'])
        self.assertTrue(result['notices'])
        with self.assertRaises(NotFoundError):self.service.get_participant_summary(short_titles=['HIDDEN'])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.snapshot = root / "tcia_snapshot.sqlite"
        self.controlled = root / "controlled_access_metadata.sqlite"
        self.nifti = root / "nifti_metadata.sqlite"
        self.pathology = root / "pathology_metadata.sqlite"
        self.clinical = root / "clinical_metadata.sqlite"
        self.participants = root / "participant_inventory.sqlite"
        self.public_non_dicom = root / "public_non_dicom_metadata.sqlite"
        self.bundle_manifest = root / "tcia_metadata_v2_bundle_manifest.json"
        self.bundle_install_state = root / "tcia_metadata_v2_install.json"
        create_base_snapshot(self.snapshot)
        create_controlled_db(self.controlled)
        create_nifti_db(self.nifti)
        create_pathology_db(self.pathology)
        create_clinical_db(self.clinical)
        create_participant_db(self.participants)
        create_public_non_dicom_db(self.public_non_dicom)
        installed_assets = [
            "tcia_snapshot.sqlite.gz",
            "participant_inventory.sqlite.gz",
            "public_non_dicom_metadata.sqlite.gz",
            "controlled_access_metadata.sqlite.gz",
            "clinical_metadata.sqlite.gz",
        ]
        components = {
            name: {
                "database_asset": asset,
                "schema_version": schema,
                "sqlite_sha256": character * 64,
                "source_manifest": f"{name}_manifest.json",
            }
            for name, asset, schema, character in (
                ("snapshot", "tcia_snapshot.sqlite.gz", 19, "a"),
                ("participant_inventory", "participant_inventory.sqlite.gz", 6, "b"),
                ("public_non_dicom", "public_non_dicom_metadata.sqlite.gz", 7, "c"),
                ("controlled_access", "controlled_access_metadata.sqlite.gz", 5, "d"),
                ("clinical", "clinical_metadata.sqlite.gz", 13, "e"),
            )
        }
        self.bundle_manifest.write_text(json.dumps({
            "artifact": "tcia_metadata_v2_bundle",
            "schema_version": 2,
            "release_channel": "stable",
            "release_tag": "tcia-metadata-v2-latest",
            "release_fingerprint": "f" * 64,
            "producer": {"commit": "test"},
            "assets": {
                asset: {"sha256": "0" * 64, "bytes": 1}
                for asset in installed_assets
            },
            "components": components,
            "profiles": {
                "research_detail": {
                    "assets": installed_assets,
                }
            },
        }))
        self.bundle_install_state.write_text(json.dumps({
            "artifact": "tcia_metadata_v2_install",
            "install_schema_version": 2,
            "generation": "test-research_detail",
            "release_fingerprint": "f" * 64,
            "installed_profile": "research_detail",
            "installed_assets": installed_assets,
        }))
        self.service = TciaQueryService(
            snapshot_db=self.snapshot,
            controlled_db=self.controlled,
            nifti_db=self.nifti,
            pathology_db=self.pathology,
            clinical_db=self.clinical,
            participant_db=self.participants,
            public_non_dicom_db=self.public_non_dicom,
            bundle_manifest=self.bundle_manifest,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_datacite_metadata_and_citation_formats_are_exposed(self) -> None:
        search = DataCiteSearchResponse.model_validate(
            self.service.search_datacite_dois(short_titles=["TCGA-BRCA"])
        )
        self.assertEqual(search.dois[0].citation_count, 5)
        detail = DataCiteDetailResponse.model_validate(
            self.service.get_datacite_doi("10.7937/TEST", citation_style="bibtex")
        )
        self.assertIn("@dataset{", detail.record.formatted_citation)
        self.assertEqual(detail.record.creators[0]["name"], "Doe, Jane")

    def test_verified_publications_and_dataset_impact_are_exposed(self) -> None:
        publications = VerifiedPublicationsResponse.model_validate(
            self.service.search_verified_publications(short_titles=["TCGA-BRCA"])
        )
        self.assertEqual(publications.count, 1)
        self.assertEqual(publications.publications[0].rec_number, "42")
        impact = DatasetImpactResponse.model_validate(
            self.service.get_dataset_impact("TCGA-BRCA")
        )
        self.assertEqual(impact.impacts[0].verified_analytical_publication_count, 1)
        self.assertEqual(impact.impacts[0].datacite_download_count, 20)

    def test_v2_configuration_does_not_fall_back_to_legacy_cache_databases(self) -> None:
        root = Path(self.tmp.name)
        skill_root = root / "skill"
        cache = skill_root / "cache"
        cache.mkdir(parents=True)
        (cache / "nifti_metadata.sqlite").touch()
        (cache / "pathology_metadata.sqlite").touch()
        v2_root = root / "v2"
        v2_root.mkdir()

        with patch.dict(
            os.environ,
            {
                "TCIA_V2_INSTALL_DIR": str(v2_root),
                "TCIA_NIFTI_METADATA_DB": "",
                "TCIA_PATHOLOGY_METADATA_DB": "",
            },
        ):
            service = TciaQueryService(skill_root=skill_root)

        self.assertEqual(
            service.nifti_db,
            v2_root / ".legacy-not-configured" / "nifti_metadata.sqlite",
        )
        self.assertEqual(
            service.pathology_db,
            v2_root / ".legacy-not-configured" / "pathology_metadata.sqlite",
        )
        self.assertFalse(service.nifti_db.exists())
        self.assertFalse(service.pathology_db.exists())

    def test_snapshot_info_reports_sidecars_and_new_capabilities(self) -> None:
        info = self.service.snapshot_info()
        self.assertTrue(info["snapshot_exists"])
        self.assertTrue(info["controlled_access_db_exists"])
        self.assertTrue(info["nifti_metadata_db_exists"])
        self.assertTrue(info["pathology_metadata_db_exists"])
        self.assertTrue(info["clinical_metadata_db_exists"])
        self.assertTrue(info["participant_inventory_db_exists"])
        self.assertTrue(info["public_non_dicom_metadata_db_exists"])
        self.assertEqual(info["v2_bundle"]["release_channel"], "stable")
        self.assertEqual(info["participant_counts"]["participants"], 1)
        self.assertEqual(info["clinical_counts"]["image_linked_subjects"], 1)
        self.assertTrue(info["capabilities"]["release_history"])
        self.assertTrue(info["capabilities"]["external_resource_labels"])

    def test_bundle_info_uses_manifest_without_sqlite_recounts(self) -> None:
        for name in (
            "_connect_snapshot",
            "_connect_controlled",
            "_connect_nifti",
            "_connect_pathology",
            "_connect_clinical",
            "_connect_participants",
            "_connect_public_non_dicom",
        ):
            setattr(self.service, name, lambda: self.fail("bundle_info opened SQLite"))
        info = self.service.bundle_info()
        self.assertEqual(info["v2_bundle"]["release_fingerprint"], "f" * 64)
        self.assertEqual(info["v2_install"]["install_schema_version"], 2)
        self.assertEqual(info["v2_install"]["generation"], "test-research_detail")
        self.assertTrue(info["v2_capabilities"]["participant_search"])
        self.assertTrue(info["v2_capabilities"]["public_non_dicom_detail"])
        self.assertNotIn("participant_counts", info)

    def test_streamlined_defaults_ignore_legacy_files_in_v2_directory(self) -> None:
        root = Path(self.tmp.name) / "isolated-skill"
        v2_root = root / "cache" / "tcia-metadata-v2-latest"
        v2_root.mkdir(parents=True)
        (v2_root / "nifti_metadata.sqlite").touch()
        (v2_root / "pathology_metadata.sqlite").touch()
        with patch.dict(os.environ, {"TCIA_V2_INSTALL_DIR": str(v2_root)}, clear=False):
            service = TciaQueryService(skill_root=root)
        self.assertEqual(
            service.nifti_db,
            v2_root / ".legacy-not-configured" / "nifti_metadata.sqlite",
        )
        self.assertEqual(
            service.pathology_db,
            v2_root / ".legacy-not-configured" / "pathology_metadata.sqlite",
        )

    def test_search_datasets_filters_external_clinical_resource(self) -> None:
        result = self.service.search_datasets(
            external_resources=["Clinical"],
            has_external_clinical_resource=True,
        )
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["datasets"][0]["short_title"], "TCGA-BRCA")
        self.assertEqual(result["datasets"][0]["external_resource_labels"], ["Clinical", "Genomics"])
        self.assertNotIn("summary", result["datasets"][0])
        self.assertNotIn("program", result["datasets"][0])

    def test_wordpress_numeric_strings_are_normalized_for_strict_models(self) -> None:
        search = DatasetSearchResponse.model_validate(self.service.search_datasets())
        detail = DatasetDetailResponse.model_validate(
            self.service.get_dataset("TCGA-BRCA")
        )
        downloads = DownloadsResponse.model_validate(
            self.service.get_current_downloads("TCGA-BRCA")
        )

        self.assertEqual(search.datasets[0].subjects, 100)
        self.assertEqual(detail.datasets[0].subjects, 100)
        self.assertEqual(downloads.downloads[0].subjects, 100)
        self.assertEqual(downloads.downloads[0].studies, 10)
        self.assertEqual(downloads.downloads[0].series, 20)
        self.assertEqual(downloads.downloads[0].images, 2000)

    def test_get_dataset_includes_downloads_and_related_fields(self) -> None:
        result = self.service.get_dataset("TCGA-BRCA")
        self.assertEqual(result["datasets"][0]["current_version_number"], "2")
        self.assertEqual(result["current_downloads"][0]["data_types"], ["MR", "SEG"])
        self.assertEqual(result["datasets"][0]["summary"], "Breast MRI and CT data")

    def test_catalog_labels_match_whole_values_in_both_snapshot_formats(self) -> None:
        with connect(self.snapshot) as conn:
            conn.execute(
                """UPDATE agent_dataset_access_summary
                   SET download_data_types='RTSTRUCT; Optical; MR',
                       cancer_types='Breast, NOS; Cancer'
                   WHERE short_title='TCGA-BRCA'"""
            )
            conn.execute(
                """UPDATE agent_current_downloads SET data_types='["RTSTRUCT", "MR"]'
                   WHERE download_id='download-1'"""
            )
        for label in ("CT", "PT", "%", "M_"):
            with self.subTest(label=label):
                result = self.service.search_datasets(short_titles=["TCGA-BRCA"], modalities=[label])
                self.assertEqual(result["count"], 0)
        result = self.service.search_datasets(
            short_titles=["TCGA-BRCA"], modalities=[" mr ", "rtstruct"],
            cancer_types=["breast, nos"],
        )
        self.assertEqual(result["count"], 1)
        self.assertEqual(self.service.get_current_downloads("TCGA-BRCA", modalities=["CT"])["count"], 0)
        self.assertEqual(self.service.get_current_downloads("TCGA-BRCA", modalities=["rtstruct"])["count"], 1)
        scope = {"short_titles": ["TCGA-BRCA"], "modalities": ["rtstruct"]}
        self.assertEqual(self.service.find_dicom_annotations(**scope)["count"], 1)
        with connect(self.snapshot) as conn:
            conn.execute("""UPDATE agent_current_downloads SET file_types='["Non-DICOM"]'
                            WHERE download_id='download-1'""")
        self.assertEqual(self.service.find_dicom_annotations(**scope)["count"], 0)

    def test_related_results_match_whole_collection_titles_in_lists_and_prose(self) -> None:
        with connect(self.snapshot) as conn:
            for title, sources in (
                ("ExactList", '["tcga-brca", "Other"]'),
                ("ExactProse", "Derived from TCGA-BRCA."),
                ("PrefixOnly", "Derived from TCGA-BRCA-Subset"),
                ("SuffixOnly", "other_TCGA-BRCA"),
                ("DottedSuffix", "TCGA-BRCA.2"),
            ):
                conn.execute(
                    """INSERT INTO agent_dataset_access_summary
                       SELECT * FROM agent_dataset_access_summary WHERE short_title='TCGA-BRCA'"""
                )
                conn.execute(
                    """UPDATE agent_dataset_access_summary SET short_title=?, source_collections=?,
                       source='analysis-results', dataset_type='Analysis Result'
                       WHERE rowid=(SELECT max(rowid) FROM agent_dataset_access_summary)""",
                    (title, sources),
                )
        result = self.service.get_dataset("TCGA-BRCA")
        self.assertEqual(
            [row["short_title"] for row in result["related_analysis_results"]],
            ["ExactList", "ExactProse"],
        )

    def test_dataset_type_aliases_share_search_and_participant_scope(self) -> None:
        self.install_curated_fixture()
        with connect(self.participants) as conn:
            conn.execute(
                """INSERT INTO agent_participant_search
                   SELECT * FROM agent_participant_search WHERE participant_key='participant-1'"""
            )
            conn.execute(
                """UPDATE agent_participant_search SET participant_key='derived', short_title='Derived',
                   dataset_type='Analysis Result'
                   WHERE rowid=(SELECT max(rowid) FROM agent_participant_search)"""
            )
        for kind in ("analysis_result", "Analysis Result", "analysis-results"):
            with self.subTest(kind=kind):
                datasets = self.service.search_datasets(dataset_type=kind)["datasets"]
                self.assertEqual([row["short_title"] for row in datasets], ["Derived"])
                participants = self.service.search_participants(dataset_type=kind)["participants"]
                self.assertEqual([row["participant_key"] for row in participants], ["derived"])
                self.assertEqual(self.service.get_participant_summary(dataset_type=kind)["participant_count"], 1)
                self.assertEqual(self.service.get_dataset_v1_releases(dataset_type=kind)["count"], 0)
        client = TestClient(create_app(self.service))
        for route in ("datasets/search", "participants/search", "participants/summary"):
            response = client.post(f"/v2/{route}", json={"dataset_type": "unknown"})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["code"], "invalid_request")

    def test_search_cursor_is_stable_and_bound_to_filters(self) -> None:
        with connect(self.snapshot) as conn:
            conn.execute(
                "INSERT INTO agent_dataset_access_summary "
                "SELECT * FROM agent_dataset_access_summary WHERE short_title='TCGA-BRCA'"
            )
            conn.execute(
                "UPDATE agent_dataset_access_summary SET short_title='ZZZ-TEST', title='Second' "
                "WHERE rowid=(SELECT max(rowid) FROM agent_dataset_access_summary)"
            )
        search_filters = {"short_titles": ["TCGA-BRCA", "ZZZ-TEST"], "limit": 1}
        first = self.service.search_datasets(**search_filters)
        self.assertTrue(first["has_more"])
        self.assertTrue(first["truncated"])
        second = self.service.search_datasets(
            **search_filters, cursor=first["next_cursor"]
        )
        self.assertEqual(second["datasets"][0]["short_title"], "ZZZ-TEST")
        self.assertFalse(second["has_more"])
        with self.assertRaises(InvalidRequestError):
            self.service.search_datasets(query="different", limit=1, cursor=first["next_cursor"])
        with self.assertRaises(InvalidRequestError):
            self.service.search_datasets(
                short_titles=search_filters["short_titles"],
                limit=2,
                cursor=first["next_cursor"],
            )

    def test_limit_validation_does_not_silently_clamp(self) -> None:
        for invalid in (0, 201, "many"):
            with self.subTest(invalid=invalid), self.assertRaises(InvalidRequestError):
                self.service.search_datasets(limit=invalid)

    def test_connections_are_intrinsically_read_only(self) -> None:
        with self.service._connect_snapshot() as conn:
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 2000)
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE forbidden_write (id INTEGER)")

    def test_public_snapshot_dtos_do_not_expose_host_paths(self) -> None:
        for payload in (self.service.bundle_info(), self.service.snapshot_info()):
            serialized = json.dumps(payload)
            self.assertNotIn(str(Path(self.tmp.name)), serialized)

    def test_readiness_is_cheap_and_artifact_aware(self) -> None:
        readiness = self.service.readiness_info()
        self.assertEqual(readiness["status"], "ready")
        self.assertEqual(readiness["release_fingerprint"], "f" * 64)
        with patch.object(
            self.service, "_connect_participants",
            side_effect=AssertionError("cached readiness reopened SQLite"),
        ):
            self.assertEqual(self.service.readiness_info(), readiness)

    def test_readiness_rejects_malformed_and_incoherent_install_state(self) -> None:
        manifest_text = self.bundle_manifest.read_text()
        receipt_text = self.bundle_install_state.read_text()
        schema_mismatch = json.loads(manifest_text)
        schema_mismatch["components"]["snapshot"]["schema_version"] = 999
        mutations = (
            (self.bundle_manifest, "{bad"),
            (self.bundle_install_state, "{bad"),
            (
                self.bundle_manifest,
                json.dumps({**json.loads(manifest_text), "release_fingerprint": ""}),
            ),
            (
                self.bundle_install_state,
                json.dumps({**json.loads(receipt_text), "release_fingerprint": "x" * 64}),
            ),
            (
                self.bundle_install_state,
                json.dumps({**json.loads(receipt_text), "installed_profile": "unknown"}),
            ),
            (
                self.bundle_manifest,
                json.dumps({**json.loads(manifest_text), "components": {}}),
            ),
            (self.bundle_manifest, json.dumps(schema_mismatch)),
        )
        for path, payload in mutations:
            with self.subTest(payload=payload[:40]):
                self.bundle_manifest.write_text(manifest_text)
                self.bundle_install_state.write_text(receipt_text)
                path.write_text(payload)
                self.service._readiness_cache = None
                with self.assertRaises(ServiceUnavailableError):
                    self.service.readiness_info()
        self.bundle_manifest.write_text(manifest_text)
        self.bundle_install_state.write_text(receipt_text)

    def test_readiness_inventory_covers_clinical_only_subject_query(self) -> None:
        self.assertIn(
            "agent_clinical_all_subjects",
            REQUIRED_PUBLIC_QUERY_OBJECTS["clinical_metadata.sqlite.gz"],
        )
        with connect(self.clinical) as conn:
            conn.execute("DROP TABLE agent_clinical_all_subjects")
        self.service._readiness_cache = None
        with self.assertRaisesRegex(
            ServiceUnavailableError, "agent_clinical_all_subjects"
        ):
            self.service.readiness_info()

    def test_readiness_rejects_component_dataset_mismatch(self) -> None:
        with connect(self.public_non_dicom) as conn:
            conn.execute(
                "INSERT INTO agent_public_non_dicom_assets "
                "SELECT * FROM agent_public_non_dicom_assets WHERE asset_id='pnd-1'"
            )
            conn.execute(
                "UPDATE agent_public_non_dicom_assets SET asset_id='hidden-asset', "
                "short_title='HIDDEN' WHERE rowid=(SELECT max(rowid) FROM agent_public_non_dicom_assets)"
            )
        self.service._readiness_cache = None
        with self.assertRaisesRegex(ServiceUnavailableError, "absent from the visible"):
            self.service.readiness_info()
        with patch.object(
            self.service, "_connect_public_non_dicom",
            side_effect=AssertionError("cached failure reopened SQLite"),
        ), self.assertRaisesRegex(ServiceUnavailableError, "absent from the visible"):
            self.service.readiness_info()

    def test_cursor_rejects_install_identity_change(self) -> None:
        first = self.service.search_datasets(limit=1)
        manifest = json.loads(self.bundle_manifest.read_text())
        receipt = json.loads(self.bundle_install_state.read_text())
        manifest["release_fingerprint"] = "9" * 64
        receipt["release_fingerprint"] = "9" * 64
        self.bundle_manifest.write_text(json.dumps(manifest))
        self.bundle_install_state.write_text(json.dumps(receipt))
        with self.assertRaisesRegex(InvalidRequestError, "does not match"):
            self.service.search_datasets(limit=1, cursor=first["next_cursor"])

    def test_cursor_rejects_same_declared_identity_file_mutations(self) -> None:
        first = self.service.search_datasets(limit=1)
        with connect(self.snapshot) as conn:
            conn.execute(
                "INSERT INTO agent_dataset_access_summary "
                "SELECT * FROM agent_dataset_access_summary WHERE short_title='TCGA-BRCA'"
            )
            conn.execute(
                "UPDATE agent_dataset_access_summary SET id='inserted', "
                "short_title='000-FIRST', title='Inserted first' "
                "WHERE rowid=(SELECT max(rowid) FROM agent_dataset_access_summary)"
            )
        with self.assertRaisesRegex(InvalidRequestError, "does not match"):
            self.service.search_datasets(limit=1, cursor=first["next_cursor"])

        after_insert = self.service.search_datasets(limit=1)
        with connect(self.snapshot) as conn:
            conn.execute(
                "DELETE FROM agent_dataset_access_summary WHERE id='inserted'"
            )
        with self.assertRaisesRegex(InvalidRequestError, "does not match"):
            self.service.search_datasets(limit=1, cursor=after_insert["next_cursor"])

        before_reorder = self.service.search_datasets(limit=1)
        with connect(self.snapshot) as conn:
            conn.execute(
                "UPDATE agent_dataset_access_summary SET short_title='000-REORDERED' "
                "WHERE short_title='TCGA-BRCA'"
            )
        with self.assertRaisesRegex(InvalidRequestError, "does not match"):
            self.service.search_datasets(limit=1, cursor=before_reorder["next_cursor"])

    def test_release_history_tools(self) -> None:
        versions = self.service.get_dataset_versions("TCGA-BRCA")
        self.assertTrue(versions["available"])
        self.assertEqual(versions["versions"][0]["version_number"], "1")
        with connect(self.snapshot) as conn:
            conn.execute(
                "INSERT INTO agent_dataset_v1_releases "
                "SELECT * FROM agent_dataset_v1_releases"
            )
            conn.execute(
                "UPDATE agent_dataset_v1_releases SET id='2', version_id='202', "
                "v1_release_date='2026-05-01' "
                "WHERE rowid=(SELECT max(rowid) FROM agent_dataset_v1_releases)"
            )
        releases = self.service.get_dataset_v1_releases(
            released_since="2025-01-01", limit=1
        )
        self.assertEqual(releases["v1_releases"][0]["v1_release_date"], "2026-05-01")
        self.assertTrue(releases["has_more"])
        second = self.service.get_dataset_v1_releases(
            released_since="2025-01-01", limit=1, cursor=releases["next_cursor"]
        )
        self.assertEqual(second["v1_releases"][0]["v1_release_date"], "2025-05-01")
        self.assertIn("newest-first", releases["note"])

    def test_controlled_access_sidecar_query(self) -> None:
        result = self.service.get_controlled_access_files(
            "AAPM-RT-MAC",
            modalities=["RTSTRUCT"],
            file_types=[" dicom "],
            has_drs_uri=True,
        )
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["files"][0]["drs_uri"], "drs://nci-crdc.datacommons.io/file-1")
        partial = self.service.get_controlled_access_files("AAPM-RT-MAC", file_types=["ICOM"])
        self.assertEqual(partial["count"], 0)

    def test_nifti_sidecar_queries(self) -> None:
        datasets = self.service.find_nifti_datasets(modalities=["MR"])
        self.assertEqual(datasets["count"], 1)
        files = self.service.get_nifti_files("BCBM-RadioGenomics", modalities=["MR"])
        self.assertEqual(files["files"][0]["series_instance_uid"], "3.4")
        derived = self.service.get_nifti_derived_objects("BCBM-RadioGenomics", linked_only=True)
        self.assertEqual(derived["count"], 1)
        self.assertEqual(
            derived["derived_objects"][0]["source_nifti_volume_file_name"],
            "image.nii.gz",
        )
        characteristics = self.service.get_nifti_characteristics(
            "BCBM-RadioGenomics",
            object_roles=["segmentation"],
            associated_imaging_modalities=["MR"],
            has_source_reference=True,
        )
        self.assertEqual(characteristics["count"], 1)
        self.assertEqual(characteristics["characteristics"][0]["source_access_level"], "open")
        review = self.service.find_nifti_review_issues(short_titles=["BCBM-RadioGenomics"])
        self.assertEqual(review["count"], 1)
        self.assertEqual(review["review_issues"][0]["status"], "manual_review")
        resolved = self.service.find_nifti_review_issues(statuses=["resolved"])
        self.assertEqual(resolved["count"], 1)
        package_files = self.service.get_nifti_package_files("BCBM-RadioGenomics", file_exts=["gz"])
        self.assertEqual(package_files["count"], 1)

    def test_pathology_sidecar_queries(self) -> None:
        datasets = self.service.find_pathology_datasets(has_pathdb=True)
        self.assertEqual(datasets["count"], 1)
        downloads = self.service.get_pathology_downloads(short_titles=["CPTAC-STAD"])
        self.assertEqual(downloads["count"], 1)
        package_files = self.service.get_pathology_package_files("CPTAC-STAD", file_exts=["svs"])
        self.assertEqual(package_files["count"], 1)
        files = self.service.get_pathology_file_objects("CPTAC-STAD", file_roles=["wsi"])
        self.assertEqual(files["count"], 1)
        disparities = self.service.get_pathology_disparities(short_titles=["CPTAC-STAD"])
        self.assertEqual(disparities["count"], 1)

    def test_clinical_sidecar_queries(self) -> None:
        datasets = self.service.find_clinical_datasets(
            source_kinds=["tcia_clinical_download"],
            concepts=["response"],
            has_conflicts=True,
            has_clinical_only_subjects=True,
        )
        self.assertEqual(datasets["count"], 1)
        self.assertEqual(datasets["datasets"][0]["concepts"], 2)

        subjects = self.service.get_clinical_subjects("TCGA-BRCA", subject_ids=["BRCA-1"])
        self.assertEqual(subjects["count"], 1)
        self.assertTrue(subjects["subjects"][0]["has_imaging"])
        self.assertEqual(subjects["subjects"][0]["resolved_values"]["response"], "pCR")

        all_subjects = self.service.get_clinical_subjects(
            "TCGA-BRCA", include_clinical_only=True
        )
        self.assertEqual(all_subjects["count"], 2)

        facts = self.service.get_clinical_facts(
            "TCGA-BRCA", subject_id="BRCA-1", concepts=["response"]
        )
        self.assertEqual(facts["count"], 2)
        self.assertEqual(facts["facts"][0]["source_priority"], 400)
        self.assertEqual(facts["facts"][0]["provenance"], {"row_number": 2})

        conflicts = self.service.get_clinical_conflicts(
            "TCGA-BRCA", subject_id="BRCA-1"
        )
        self.assertEqual(conflicts["count"], 1)
        self.assertEqual(conflicts["conflicts"][0]["values_seen"], ["Yes", "pCR"])

    def test_v2_participant_queries_preserve_identity_and_coverage(self) -> None:
        participants = self.service.search_participants(
            query="brca-1", modalities=["MR"], access_levels=["open"]
        )
        self.assertEqual(participants["count"], 1)
        self.assertEqual(participants["participants"][0]["source_namespaces"], [
            "tcia_subject_id", "idc_patient_id"
        ])
        ct_participants = self.service.search_participants(
            query="brca-1", modalities=["CT"], access_levels=["open"]
        )
        self.assertEqual(ct_participants["count"], 1)
        detail = self.service.get_participant(
            short_title="TCGA-BRCA", participant_id="brca-1"
        )
        self.assertEqual(detail["participant"]["participant_key"], "participant-1")
        assets = self.service.get_participant_assets(
            "participant-1", data_domains=["radiology"]
        )
        self.assertEqual(assets["assets"][0]["file_format"], "DICOM")
        coverage = self.service.get_dataset_participant_coverage("TCGA-BRCA")
        self.assertEqual(coverage["participant_count"], 2)
        self.assertFalse(coverage["coverage_complete"])
        self.assertEqual(len(coverage["unlinked_dataset_assets"]), 1)
        issues = self.service.find_participant_link_issues(statuses=["review_required"])
        self.assertEqual(issues["count"], 1)

    def test_v2_participant_queries_expose_wordpress_facets_and_geometry(self) -> None:
        with connect(self.participants) as conn:
            conn.executescript(
                """
                ALTER TABLE participant_assets ADD COLUMN data_category TEXT;
                ALTER TABLE participant_assets ADD COLUMN data_type TEXT;
                ALTER TABLE participant_assets ADD COLUMN geometry_status TEXT;
                ALTER TABLE participant_assets ADD COLUMN geometry_checked_count INTEGER;
                ALTER TABLE participant_assets ADD COLUMN geometry_regular_count INTEGER;
                ALTER TABLE participant_assets ADD COLUMN geometry_not_regular_count INTEGER;
                ALTER TABLE participant_assets ADD COLUMN geometry_not_checked_count INTEGER;
                ALTER TABLE participant_assets ADD COLUMN geometry_source TEXT;
                ALTER TABLE agent_participant_assets ADD COLUMN data_category TEXT;
                ALTER TABLE agent_participant_assets ADD COLUMN data_type TEXT;
                ALTER TABLE agent_participant_assets ADD COLUMN geometry_status TEXT;
                UPDATE participant_assets
                SET data_category='Radiology', data_type=modality,
                    geometry_status='not_checked', geometry_not_checked_count=1,
                    geometry_source='not_assessed'
                WHERE data_domain='radiology';
                UPDATE participant_assets
                SET data_category='Clinical Data', data_type='Clinical Data;Tabular Data',
                    geometry_status='not_applicable', geometry_not_checked_count=0,
                    geometry_source='not_applicable'
                WHERE data_domain='clinical';
                UPDATE agent_participant_assets
                SET data_category='Radiology', data_type=modality,
                    geometry_status='not_checked', geometry_not_checked_count=1,
                    geometry_source='not_assessed'
                WHERE data_domain='radiology';
                """
            )

        participants = self.service.search_participants(
            query="brca-1",
            data_categories=["Radiology"],
            data_types=["MR"],
            file_formats=["DICOM"],
            geometry_statuses=["not_checked"],
            access_levels=["open"],
        )
        self.assertEqual(participants["count"], 1)
        row = participants["participants"][0]
        self.assertIn("Radiology", row["data_categories"])
        self.assertIn("MR", row["data_types"])
        self.assertIn("not_checked", row["geometry_statuses"])
        self.assertEqual(row["geometry_not_checked_count"], 2)

        cross_asset_mix = self.service.search_participants(
            query="brca-1",
            data_categories=["Radiology"],
            data_types=["Clinical Data"],
        )
        self.assertEqual(cross_asset_mix["count"], 0)

        assets = self.service.get_participant_assets(
            "participant-1",
            data_categories=["Radiology"],
            data_types=["MR"],
            file_formats=["DICOM"],
            geometry_statuses=["not_checked"],
        )
        self.assertEqual(assets["count"], 1)
        self.assertEqual(assets["assets"][0]["data_category"], "Radiology")

    def test_compatibility_participant_queries_use_normalized_modalities(self) -> None:
        with connect(self.participants) as conn:
            conn.execute(
                "UPDATE agent_participant_search SET modalities = 'CT;SEG;SR' "
                "WHERE participant_key = 'participant-1'"
            )
            conn.execute("DROP TABLE participant_assets")
            conn.execute("DROP TABLE participants")

        participants = self.service.search_participants(
            query="brca-1", modalities=["CT"], access_levels=["open"]
        )
        self.assertEqual(participants["count"], 1)
        coverage = self.service.get_dataset_participant_coverage("TCGA-BRCA")
        self.assertEqual(coverage["participant_count"], 1)

    def test_v2_public_non_dicom_query(self) -> None:
        with connect(self.public_non_dicom) as conn:
            conn.execute(
                "ALTER TABLE agent_public_non_dicom_assets ADD COLUMN geometry_status TEXT"
            )
            conn.execute(
                "UPDATE agent_public_non_dicom_assets SET geometry_status = "
                "CASE WHEN file_format = 'NIfTI' THEN 'not_checked' ELSE 'not_applicable' END"
            )
        result = self.service.find_public_non_dicom_assets(
            short_titles=["TCGA-BRCA"],
            participant_id="brca-1",
            file_formats=["NIfTI"],
            modalities=["MR"],
            geometry_statuses=["not_checked"],
        )
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["assets"][0]["file_name"], "image.nii.gz")
        self.assertEqual(result["public_dicom_detail_route"], "IDC/idc-index")

        annotations = self.service.find_public_non_dicom_assets(
            short_titles=["TCGA-BRCA"], requires_annotations=True
        )
        self.assertEqual(annotations["count"], 1)
        self.assertEqual(annotations["assets"][0]["object_role"], "segmentation")
        self.assertEqual(
            annotations["annotation_roles"],
            ["annotation", "annotation_snapshot", "segmentation"],
        )
        self.assertIn("does not infer", annotations["annotation_relationship_scope"])

    def test_dicom_annotation_limit_is_applied_after_annotation_filter(self) -> None:
        result = self.service.find_dicom_annotations(limit=1)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["downloads"][0]["short_title"], "TCGA-BRCA")
        self.assertIn("does not model", result["scope"])
        self.assertEqual(
            result["public_dicom_annotation_detail"]["SEG"],
            "IDC idc-index seg_index",
        )

    def test_current_download_annotation_filter_precedes_limit(self) -> None:
        with connect(self.snapshot) as conn:
            conn.execute(
                "INSERT INTO agent_current_downloads "
                "SELECT * FROM agent_current_downloads WHERE short_title='TCGA-BRCA'"
            )
            conn.execute(
                "UPDATE agent_current_downloads SET download_row_id='before', "
                "download_id='000', download_title='Plain images', description='Plain images', "
                "download_types='[\"Radiology Images\"]', data_types='[\"MR\"]' "
                "WHERE rowid=(SELECT max(rowid) FROM agent_current_downloads)"
            )
        result = self.service.get_current_downloads(
            "TCGA-BRCA", requires_annotations=True, limit=1
        )
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["downloads"][0]["download_id"], "download-1")

    def test_annotation_matching_uses_exact_labels_and_bounded_text(self) -> None:
        with connect(self.snapshot) as conn:
            for row_id, title, download_types, data_types in (
                ("unlabeled", "Unlabeled DICOM images", '["Radiology Images"]', '["CT"]'),
                ("srs", "SRS imaging package", '["Radiology Images"]', '["MR"]'),
                ("measurement", "Lesion measurements", '["Radiology Images"]', '["MR"]'),
            ):
                conn.execute(
                    "INSERT INTO agent_current_downloads "
                    "SELECT * FROM agent_current_downloads WHERE short_title='TCGA-BRCA' LIMIT 1"
                )
                conn.execute(
                    "UPDATE agent_current_downloads SET download_row_id=?, download_id=?, "
                    "download_title=?, description=?, download_types=?, data_types=?, "
                    "file_types='[\"DICOM\"]' WHERE rowid=(SELECT max(rowid) FROM agent_current_downloads)",
                    (row_id, row_id, title, title, download_types, data_types),
                )
        result = self.service.get_current_downloads(
            "TCGA-BRCA", requires_annotations=True, limit=25
        )
        ids = {row["download_id"] for row in result["downloads"]}
        self.assertIn("download-1", ids)
        self.assertIn("measurement", ids)
        self.assertNotIn("unlabeled", ids)
        self.assertNotIn("srs", ids)

    def test_detail_surfaces_intersect_visible_wordpress_datasets(self) -> None:
        with connect(self.snapshot) as conn:
            conn.execute(
                "INSERT INTO agent_current_downloads "
                "SELECT * FROM agent_current_downloads WHERE short_title='TCGA-BRCA'"
            )
            conn.execute(
                "UPDATE agent_current_downloads SET download_row_id='wrong-type', "
                "download_id='wrong-type', dataset_type='Analysis Result' "
                "WHERE rowid=(SELECT max(rowid) FROM agent_current_downloads)"
            )
        self.assertNotIn(
            "wrong-type",
            {row["download_id"] for row in self.service.get_dataset("TCGA-BRCA")["current_downloads"]},
        )
        self.assertNotIn(
            "wrong-type",
            {row["download_id"] for row in self.service.get_current_downloads("TCGA-BRCA")["downloads"]},
        )

        with connect(self.public_non_dicom) as conn:
            conn.execute(
                "INSERT INTO agent_public_non_dicom_assets "
                "SELECT * FROM agent_public_non_dicom_assets WHERE asset_id='pnd-1'"
            )
            conn.execute(
                "UPDATE agent_public_non_dicom_assets SET asset_id='unknown-public', "
                "short_title='UNKNOWN' WHERE rowid=(SELECT max(rowid) FROM agent_public_non_dicom_assets)"
            )
            conn.execute(
                "INSERT INTO agent_public_non_dicom_assets "
                "SELECT * FROM agent_public_non_dicom_assets WHERE asset_id='pnd-1'"
            )
            conn.execute(
                "UPDATE agent_public_non_dicom_assets SET asset_id='wrong-type-public', "
                "dataset_type='Analysis Result' "
                "WHERE rowid=(SELECT max(rowid) FROM agent_public_non_dicom_assets)"
            )
        self.assertEqual(
            self.service.find_public_non_dicom_assets(short_titles=["UNKNOWN"])["count"], 0
        )
        self.assertNotIn(
            "wrong-type-public",
            {row["asset_id"] for row in self.service.find_public_non_dicom_assets()["assets"]},
        )

        with connect(self.participants) as conn:
            conn.execute(
                "INSERT INTO participants VALUES "
                "('unknown-participant','Collection','UNKNOWN','U-1','dataset_scoped',"
                "'resolved','source_identifier','not_asserted')"
            )
            conn.execute(
                "INSERT INTO agent_participant_search SELECT * FROM agent_participant_search LIMIT 1"
            )
            conn.execute(
                "UPDATE agent_participant_search SET participant_key='unknown-participant', "
                "short_title='UNKNOWN', display_participant_id='U-1' "
                "WHERE rowid=(SELECT max(rowid) FROM agent_participant_search)"
            )
            conn.execute(
                "INSERT INTO agent_participant_assets SELECT * FROM agent_participant_assets LIMIT 1"
            )
            conn.execute(
                "UPDATE agent_participant_assets SET participant_asset_id='unknown-asset', "
                "short_title='UNKNOWN' WHERE rowid=(SELECT max(rowid) FROM agent_participant_assets)"
            )
            conn.execute(
                "INSERT INTO agent_participant_assets SELECT * FROM agent_participant_assets LIMIT 1"
            )
            conn.execute(
                "UPDATE agent_participant_assets SET participant_asset_id='wrong-type-asset', "
                "dataset_type='Analysis Result', short_title='TCGA-BRCA' "
                "WHERE rowid=(SELECT max(rowid) FROM agent_participant_assets)"
            )
        self.assertEqual(
            self.service.search_participants(short_titles=["UNKNOWN"])["count"], 0
        )
        with self.assertRaises(NotFoundError):
            self.service.get_participant(participant_key="unknown-participant")
        visible_assets = self.service.get_participant_assets("participant-1")
        self.assertNotIn(
            "unknown-asset", {row["participant_asset_id"] for row in visible_assets["assets"]}
        )
        self.assertNotIn(
            "wrong-type-asset", {row["participant_asset_id"] for row in visible_assets["assets"]}
        )

        with connect(self.clinical) as conn:
            conn.execute(
                "INSERT INTO agent_clinical_dataset_summary SELECT * FROM agent_clinical_dataset_summary"
            )
            conn.execute(
                "UPDATE agent_clinical_dataset_summary SET short_title='UNKNOWN' "
                "WHERE rowid=(SELECT max(rowid) FROM agent_clinical_dataset_summary)"
            )
        self.assertEqual(
            self.service.find_clinical_datasets(short_titles=["UNKNOWN"])["count"], 0
        )
        with self.assertRaises(NotFoundError):
            self.service.get_clinical_subjects("UNKNOWN")

        with self.assertRaises(NotFoundError):
            self.service.get_controlled_access_files("UNKNOWN")
        with connect(self.controlled) as conn:
            conn.execute(
                "INSERT INTO agent_controlled_files SELECT * FROM agent_controlled_files"
            )
            conn.execute(
                "UPDATE agent_controlled_files SET file_id='wrong-type-controlled', "
                "dataset_type='Analysis Result' "
                "WHERE rowid=(SELECT max(rowid) FROM agent_controlled_files)"
            )
        controlled = self.service.get_controlled_access_files("AAPM-RT-MAC")
        self.assertNotIn(
            "wrong-type-controlled", {row["file_id"] for row in controlled["files"]}
        )

    def test_real_fixture_payloads_validate_against_public_v2_models(self) -> None:
        cases = (
            (BundleResponse, self.service.bundle_info()),
            (DatasetSearchResponse, self.service.search_datasets()),
            (DatasetDetailResponse, self.service.get_dataset("TCGA-BRCA")),
            (DownloadsResponse, self.service.get_current_downloads("TCGA-BRCA")),
            (AccessSummaryResponse, self.service.summarize_access("TCGA-BRCA")),
            (ParticipantsResponse, self.service.search_participants()),
            (ParticipantDetailResponse, self.service.get_participant(participant_key="participant-1")),
            (AssetsResponse, self.service.get_participant_assets("participant-1")),
            (CoverageResponse, self.service.get_dataset_participant_coverage("TCGA-BRCA")),
            (LinkIssuesResponse, self.service.find_participant_link_issues()),
            (AssetsResponse, self.service.find_public_non_dicom_assets()),
            (DatasetVersionsResponse, self.service.get_dataset_versions("TCGA-BRCA")),
            (V1ReleasesResponse, self.service.get_dataset_v1_releases()),
            (ControlledDatasetsResponse, self.service.find_controlled_access_datasets()),
            (ControlledFilesResponse, self.service.get_controlled_access_files("AAPM-RT-MAC")),
            (DicomAnnotationsResponse, self.service.find_dicom_annotations()),
            (ClinicalDatasetsResponse, self.service.find_clinical_datasets()),
            (ClinicalSubjectsResponse, self.service.get_clinical_subjects("TCGA-BRCA")),
            (ClinicalFactsResponse, self.service.get_clinical_facts("TCGA-BRCA")),
            (ClinicalConflictsResponse, self.service.get_clinical_conflicts("TCGA-BRCA")),
        )
        for model, payload in cases:
            with self.subTest(model=model.__name__):
                model.model_validate(payload)

    def test_asset_and_clinical_routes_preserve_current_schema_fields(self) -> None:
        client = TestClient(create_app(self.service))
        cases = (
            ("/v2/participants/participant-1/assets?limit=1", "assets", "geometry_checked_count", 2),
            ("/v2/public-non-dicom/assets?short_titles=TCGA-BRCA&limit=1", "assets", "representation_provenance_class", "submitted_original"),
            ("/v2/clinical/TCGA-BRCA/subjects?limit=1", "subjects", "age_at_treatment_years", "54"),
            ("/v2/clinical/TCGA-BRCA/facts?limit=1", "facts", "qc_status", "accepted"),
        )
        for path, collection, field, expected in cases:
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()[collection][0][field], expected)

        public = client.get("/v2/public-non-dicom/assets?limit=1").json()["assets"][0]
        self.assertEqual(public["raw_values_json"], {})
        self.assertEqual(public["quality_flag_json"], {})
        fact = client.get("/v2/clinical/TCGA-BRCA/facts?limit=1").json()["facts"][0]
        self.assertIs(fact["qc_excluded"], False)

    def test_materialized_clinical_subject_nested_evidence_survives_rest_and_mcp(self) -> None:
        from scripts import tcia_clinical_metadata as clinical

        with closing(clinical.init_db(self.clinical, replace=True)) as conn:
            clinical.insert_meta(conn, "schema_version", clinical.SCHEMA_VERSION)
            cases = (
                ("official", "tcia_clinical_download", "response", "pCR", "patient", False),
                ("idc", "idc_clinical", "response", "Yes", "patient", False),
                ("dataset", "wordpress_dataset_inference", "primary_diagnosis", "Breast Cancer", "dataset", True),
                ("gdc-clinical", "gdc_tcga_primary_stage", "clinical_stage", "Stage III", "patient", False),
                ("gdc-pathologic", "gdc_tcga_primary_stage", "pathologic_stage", "Stage IVA", "patient", False),
            )
            for source_id, kind, concept, value, scope, inferred in cases:
                clinical.insert_source(
                    conn, source_id=source_id, source_kind=kind, short_title="TCGA-BRCA",
                    source_signature_value="synthetic", source_lineage=source_id,
                )
                clinical.insert_row_and_facts(
                    conn, source_id=source_id, source_kind=kind, short_title="TCGA-BRCA",
                    subject_id="BRCA-1", table_name="synthetic", row_number=1,
                    row={concept: value}, facts=[(concept, value, concept, None)],
                    has_imaging=True, evidence_scope=scope, is_inferred=inferred,
                )
            clinical.materialize_subjects(conn)
            conn.commit()

        client = TestClient(create_app(self.service))
        response = client.get("/v2/clinical/TCGA-BRCA/subjects?limit=1")
        self.assertEqual(response.status_code, 200)
        subject = response.json()["subjects"][0]
        self.assertEqual(subject["clinical_stage"], "Stage III")
        self.assertEqual(subject["pathologic_stage"], "Stage IVA")
        self.assertEqual(subject["resolved_sources"]["primary_diagnosis"], {
            "source_kind": "wordpress_dataset_inference", "source_id": "dataset",
            "source_lineage": "dataset", "priority": 50,
            "evidence_scope": "dataset", "is_inferred": True,
        })
        self.assertTrue(subject["primary_diagnosis_is_inferred"])
        conflicts = subject["conflicts"]["response"]
        self.assertEqual({row["value"] for row in conflicts}, {"pCR", "Yes"})
        self.assertEqual({row["source_id"] for row in conflicts}, {"official", "idc"})
        self.assertTrue(all("source_value" in row and "source_lineage" in row for row in conflicts))
        self.assertEqual(client.get(
            "/v2/clinical/TCGA-BRCA/subjects?include_inferred=false&limit=1"
        ).json()["count"], 0)

        async def run():
            with patch("mcp_server.tcia_query_mcp.server.service", return_value=self.service):
                return await mcp.call_tool("get_clinical_subjects", {
                    "short_title": "TCGA-BRCA", "limit": 1,
                })
        result = asyncio.run(run())
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["subjects"][0], subject)

    def test_nested_clinical_evidence_remains_strict(self) -> None:
        subject = self.service.get_clinical_subjects("TCGA-BRCA")["subjects"][0]
        malformed = (
            {"resolved_sources": {"response": {"source_kind": "synthetic", "unexpected": True}}},
            {"conflicts": {"response": [{"value": "pCR", "unexpected": True}]}},
            {"conflicts": {"response": [{"value": "pCR", "priority": "400"}]}},
        )
        for changes in malformed:
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                ClinicalSubject.model_validate({**subject, **changes})

    def test_strict_models_cover_actual_producer_view_columns(self) -> None:
        producer_views = (
            ("scripts/tcia_participant_inventory.py", "SCHEMA", "agent_participant_assets", Asset, {}),
            ("scripts/tcia_public_non_dicom_metadata.py", "SCHEMA", "agent_public_non_dicom_assets", Asset, {}),
            ("scripts/tcia_clinical_metadata.py", "SCHEMA_SQL", "agent_clinical_subjects", ClinicalSubject,
             {"resolved_values_json": "resolved_values", "resolved_sources_json": "resolved_sources", "conflicts_json": "conflicts"}),
            ("scripts/tcia_clinical_metadata.py", "SCHEMA_SQL", "agent_clinical_facts", ClinicalFact,
             {"provenance_json": "provenance"}),
        )
        root = Path(__file__).resolve().parents[2]
        for source, constant, view, model, renamed in producer_views:
            with self.subTest(view=view):
                tree = ast.parse((root / source).read_text(encoding="utf-8"))
                assignment = next(
                    node for node in tree.body
                    if isinstance(node, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == constant for target in node.targets)
                )
                schema = ast.literal_eval(assignment.value)
                with closing(sqlite3.connect(":memory:")) as conn:
                    conn.executescript(schema)
                    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({view})")}
                exposed = {renamed.get(column, column) for column in columns}
                self.assertEqual(exposed - set(model.model_fields), set())

    def test_asset_and_clinical_mcp_tools_preserve_current_schema_fields(self) -> None:
        cases = (
            ("get_participant_assets", {"participant_key": "participant-1", "limit": 1}, "assets", "geometry_checked_count", 2),
            ("find_public_non_dicom_assets", {"short_titles": ["TCGA-BRCA"], "limit": 1}, "assets", "representation_provenance_class", "submitted_original"),
            ("get_clinical_subjects", {"short_title": "TCGA-BRCA", "limit": 1}, "subjects", "age_at_treatment_years", "54"),
            ("get_clinical_facts", {"short_title": "TCGA-BRCA", "limit": 1}, "facts", "qc_status", "accepted"),
        )
        async def run():
            with patch("mcp_server.tcia_query_mcp.server.service", return_value=self.service):
                return [await mcp.call_tool(name, arguments) for name, arguments, *_ in cases]

        for (name, _, collection, field, expected), result in zip(cases, asyncio.run(run())):
            with self.subTest(tool=name):
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content[collection][0][field], expected)

    def test_public_models_reject_unknown_and_malformed_fields(self) -> None:
        search = self.service.search_datasets()
        with self.assertRaises(ValidationError):
            DatasetSearchResponse.model_validate({**search, "unexpected": True})
        with self.assertRaises(ValidationError):
            DatasetSearchResponse.model_validate(
                {**search, "datasets": [{**search["datasets"][0], "unexpected": True}]}
            )

        controlled = self.service.get_controlled_access_files("AAPM-RT-MAC")
        with self.assertRaises(ValidationError):
            ControlledFilesResponse.model_validate(
                {**controlled, "files": [{**controlled["files"][0], "anything": True}]}
            )
        with self.assertRaises(ValidationError):
            ControlledFilesResponse.model_validate({**controlled, "count": "1"})


if __name__ == "__main__":
    unittest.main()
