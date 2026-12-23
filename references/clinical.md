# Patient-Level Clinical Metadata

Use the optional `clinical_metadata.sqlite` for patient-level demographics,
diagnoses, outcomes, treatment-response labels, collection-specific source
tables, and sparse DICOM fallback fields. Confirm TCIA provenance and access in
the base snapshot first.

## Combined imaging and clinical search

Use MCP `search_participants` or REST `POST /v2/participants/search` with
`modalities`, `diagnosis`, and `primary_site` to select a cohort in one query.
All supplied criteria must match before pagination. Clinical text uses literal,
case-insensitive substring matching on resolved primary diagnosis and disease
site; it does not expand synonyms or match scan anatomy. Clinical filters support
Collections only; `dataset_type="both"` intersects with Collections. Joins use
exact, case-sensitive subject IDs within a dataset, without guessed crosswalks.

By default `include_inferred=true` allows supported dataset-derived labels.
`false` requires patient or patient-inherited evidence and non-inferred values
for each selected clinical field; unknown flags do not qualify. With no text
criteria, `false` selects participants with any patient-level clinical evidence.
Unselected fields can still be inferred and remain explicitly flagged.

The response retains `clinical_query` (criteria, matching mode, scope and snapshot)
and each participant's `clinical_match` (labels, field-level inference flags and
evidence scopes). Use clinical subject/fact/conflict tools for full source detail.
Clinical searches need the existing clinical component; unavailable metadata
raises an error rather than implying zero matches. Cursors bind the base,
participant and clinical generations. This source-only server update needs no
artifact rebuild or schema migration.

## Answering participant-level questions

Clinical aggregates and participant summaries in these artifacts are a derived
curation layer, including when they contain recorded source values. They do not
replace the dataset's TCIA WordPress description or its original clinical files.
Include that caveat in participant-level results and exports, with links back to
the dataset page and applicable source files. Preserve and explain discrepancies
rather than treating a resolved bundle value as the authoritative correction.

Participant-level describes the output grain, not a requirement that every
value was measured for that individual. For discovery, inventories, and linkage
preparation, include supported diagnosis and site inferences unless the user
requests recorded values only. Identify the evidence for each field: value,
recorded or inferred status, evidence scope, and source. A collection-derived
label remains an inference when repeated on participant rows; it does not
establish a cross-system participant match.

Resolve diagnosis and site independently. Preserve a recorded diagnosis when
the site is inferred, and vice versa. Do not use one combined inference flag to
blank both fields or drop the participant. Apply the eligibility and cohort
review rules below before assigning a collection label: a single cancer label
does not establish that healthy controls have that cancer, and multiple disease
labels do not identify each participant's subtype. If an inference cannot be
supported, retain the collection context separately and explain the unresolved
participant value.

Include all formats and access levels within the user's scope. Controlled
access limits retrieval, not inclusion of known metadata in an inventory.
Likewise, absence from IDC or a DICOM-derived imaging allowlist does not
establish absence of non-DICOM participants or supporting clinical data.
Retain clinical-only participants and known dataset/download records with
explicit linkage or access limitations; do not invent missing participant IDs
from aggregate counts or retrieve restricted data without authorization.

Before concluding that participant clinical data or inferred labels are absent:

- Compare Participant Inventory coverage with the clinical resolved views.
  `agent_clinical_subjects` filters to `has_imaging = 1`; inspect
  `agent_clinical_all_subjects` and sourced facts when known participants are
  missing. Where exposed, `agent_participant_clinical_values` provides the
  inventory-linked clinical view; it does not prove source completeness.
- Inspect current download records, explicitly linked external clinical
  resources, and related Analysis Results for supporting CSV/TSV/XLS/XLSX
  tables, including files labeled Demographic or Other. Distinguish clinical
  observations from annotation measurements and scanner/sequence metadata.
- Check ingestion status, warnings, raw source columns, and inference
  candidate/applied counts. A skipped identifier column, unmapped age field,
  or zero inference candidates can explain blank output despite available
  source data. Validate dataset-scoped identifiers before recovering values;
  never guess an ID transformation or bypass QC exclusions.

Use the selected service's coverage/fact surfaces first. If it cannot expose
the needed diagnostics, state that limitation and route to an authorized local
artifact review rather than downloading a bundle for a routine remote query.
Describe missing coverage as unavailable, not ingested, not harmonized, not
linked, restricted, or unresolved according to the evidence; a blank cell
alone does not mean the dataset lacks clinical data. Report recorded and
inferred coverage separately, with the relevant participant denominator.

## Source precedence

Resolve each concept independently:

1. Official, visible, non-controlled TCIA clinical downloads.
2. Public external clinical sources explicitly linked by the TCIA Collection,
   after their subject identifiers are validated against current TCIA
   imaging/manifest identifiers.
3. IDC clinical tables, which normalize tabular data accompanying TCIA/IDC
   collections.
4. Cancer Data Aggregator harmonized clinical metadata.
5. DICOM metadata, only when higher-priority sources are absent.
6. A single, non-generic WordPress Collection `cancer_types` or
   `cancer_locations` label, only as an explicit dataset-scope fallback when
   that subject has no patient-level diagnosis or site fact.

Never discard lower-priority values. `clinical_facts` preserves every sourced
value and `agent_clinical_conflicts` exposes disagreements. A blank
higher-priority value does not suppress a populated lower-priority value.
Controlled-access clinical files are not harvested.

Resolved subject columns use canonical display spellings for equivalent
case-only values while `clinical_facts.value_text` and
`clinical_rows.row_json` retain the source text. For example, `M`, `m`,
`male`, and `Male` resolve to `Male`; the same principle removes case-only
filter duplicates for race, site, diagnosis, and outcome values without
discarding their original evidence.

Coded demographic values are decoded only from the applicable dataset/table
dictionary. Equivalent numeric representations such as `1` and `1.0` may be
matched as the same code, but their meaning is never assumed globally.
Dataset-specific official dictionaries take precedence; EA1141, for example,
defines sex code `1` as Female, whereas several ACRIN datasets define `1` as
Male. Unmapped codes remain visible for review.

## Quality control and manual review

Clinical QC never overwrites source evidence. `clinical_rows.row_json` and
`clinical_facts.value_text` retain the ingested values.
`clinical_facts.value_resolved` contains the value eligible for subject
resolution, while `qc_excluded` and `qc_status` explain why a fact was withheld.
`clinical_qc_findings` and `agent_clinical_qc_findings` provide the rule,
severity, disposition, source row/fact identifiers, original and resolved
values, and review status.

`clinical_facts.fact_id` is an opaque, content-derived row identity rather than
a stable external identifier. The first correction-registry release deliberately
re-keys 105 HCC-TACE-Seg Pathology facts from legacy diagnosis-derived hashes to
their reviewed grade-derived hashes. The exact old-to-new mapping and source
evidence are available in the `audit_support` correction registry; the
`research_detail` profile and public MCP/REST surfaces do not expose an alias
service. Consumers that persisted those hashes must migrate them from that
release-bound audit record.

CDA rows use deterministic identities derived from dataset-scoped TCIA
identity plus canonically ordered CDA row content. A change in CDA API return
order therefore does not re-key unchanged facts. During the one-time migration
from encounter-order identities, the release change report pairs equal CDA fact
payloads as nonsemantic identity migrations and reports only unmatched value
changes as clinical additions or removals. Duplicate equal payloads are treated
as multisets, so a count imbalance remains a semantic change. When those CDA
facts feed a reviewed Analysis Result inheritance relationship, an otherwise
identical inherited fact whose only changes are opaque source-row/fact
identifiers is classified the same way; value, source, subject, and
relationship changes remain gated.

Official TCIA clinical packages can also rename versioned outer archives,
nested members, or workbooks while retaining the same clinical fact payloads.
The release change report pairs repeated equal official-download fact payloads
as deterministic multisets, just as it does for CDA; unmatched counts or any
changed subject, concept, value, source, unit, or other semantic field remain
gated. Repeated equal inherited and WordPress-inferred facts use the same
bounded identity-migration rule. All source rows, fact identities, conflicts,
and package provenance remain in the clinical artifact for audit.

The reviewed QC rules:

- convert the official `Crowds-Cure-2017` TCGA-style
  `age_at_diagnosis` field from days to years;
- exclude `Not Reported`, `not available`, and `--` from resolved ages;
- exclude DICOM `PatientAge=999Y` as a placeholder;
- exclude DICOM `PatientAge=000Y` pending dataset review, because a zero can be
  valid for a neonate but is usually a missing-value placeholder in adult
  cancer collections;
- suppress all RADCURE DICOM ages when the official TCIA clinical workbook
  provides a valid subject-level age; the raw DICOM value remains preserved;
- send RADCURE DICOM-versus-official sex disagreements to manual review while
  continuing to resolve to the official clinical value;
- treat HNC-IMRT-70-33 DICOM `PatientAge=000Y` as missing after confirming
  that TCIA publishes no patient-level clinical age alternative, CDA has no
  age or birth year, and the collection's nonzero DICOM ages span 30-83 years;
- treat DICOM `PatientAge=000Y` as a missing placeholder for the seven CMB
  collections after confirming that public CTDC participant metadata also
  contains only `000Y` or blank ages;
- treat the seven GLIS-RT and fifteen Head-Neck Cetuximab zero ages as missing
  after collection-specific cohort/range review and confirmation that TCIA
  publishes no alternative patient-level age table;
- ingest ACRIN-FMISO-Brain `A0.csv` by its `cn` identifier, retain `entryage`
  as `age_at_enrollment_years`, and exclude a DICOM zero imaging age only when
  that subject has a valid official enrollment age;
- retain Colorectal-Liver-Metastases `Age` as
  `age_at_treatment_years` because its official dictionary defines the field
  as age at operation, rather than relabeling it as imaging age;
- decode sex and vital-status values only for collections with an audited
  source dictionary, including `0=Alive` and `1=Dead` for
  Colorectal-Liver-Metastases and HistologyHSI-BC-Recurrence;
- normalize explicit categorical `--`/`not available` tokens to null;
- classify identifier warnings from dictionary/reference sheets as expected
  skips, while keeping probable patient tables without a safe ID mapping and
  genuine official-download parser failures in the manual-review queue;
- hold remaining ages outside 0–120 years for manual review; and
- exclude the known `Head-Neck-PET-CT` workbook `Explanations` row from
  patient resolution while preserving its source row.

Export the open manual-review queue with:

```bash
python scripts/tcia_clinical_metadata.py export-qc \\
  --db cache/tcia-metadata-v2-latest/clinical_metadata.sqlite \\
  --out clinical_qc_manual_review.csv
```

Add `--all` to include accepted automatic normalizations and exclusions.
Use `--collection RADCURE` (or another exact Collection short title) to
produce a dataset-specific review queue. The release retains detailed
clinical-review material in the Participant Inventory audit companion; export
a CSV locally only when a separate review file is useful.
Use `--all` when auditing accepted automatic findings, including
`accepted_skip` coverage classifications; the default export contains only
open `manual_review` findings.

Treat a direct TCIA artifact and the IDC table derived from it as one official
clinical-data lineage, not two independent confirmations. Prefer the direct
artifact on conflict. Use IDC as the operational parser/delivery route when the
original TCIA package is SAS, Access, or another format the direct harvester
cannot safely parse. Preserve IDC codes, labels, and value mappings.

CDA remains a secondary enrichment layer and its source commons remain
authoritative. DICOM demographics can be missing, inconsistently encoded, or
repeated across series.

WordPress fallback values are collection-associated inferences, not confirmed
individual diagnoses. Apply them only to subjects in the imaging allowlist,
only from visible Collection records, and only when the relevant label contains
one meaningful value. Reject Analysis Results, multi-label values, and generic
labels such as `Various`, `Multiple`, `Mixed`, `Other`, or `Unknown`. Do not
create a fallback fact when any patient-level source already populated that
concept.

Treat `screen*` in a Collection short title, title, summary, abstract, or
detailed description as a review signal. When such a Collection has exactly one
otherwise-eligible cancer label and no `Non-Cancer`, `No Cancer`, or
`Cancer-Free` designation:

- set `review_required = 1` with
  `review_reason = 'screening_single_diagnosis_without_non_cancer'`;
- suppress both diagnosis and site inference;
- add a `screening_dataset_review_required` build warning; and
- continue ingesting patient-level official, IDC, CDA, or DICOM facts normally.

This is deliberately conservative. Text such as “screened for study inclusion”
or laboratory screening can create false-positive review flags; resolve those
through explicit curator review rather than weakening the automatic safety
gate. A resolved exception remains auditable with
`review_required = 0`, a `screening_review_resolved_*` review reason, and
`review_evidence`.

The first curated resolution is `ACRIN-6698`. TCIA states that 406 women with
invasive breast cancer were prospectively enrolled, and its official 385-row
ancillary workbook contains no contradictory non-cancer indicator. Four
subjects have age, race, lesion type, SBR grade, and pCR all blank; those blanks
are treated as missing ancillary data rather than evidence against the cohort
diagnosis. The single Collection diagnosis/site fallback is therefore allowed
for image-linked ACRIN-6698 subjects lacking a patient-level diagnosis/site.

`HNSCC` is also a curated false-positive screening match. The Collection's
opening sentence states that it contains data from 627 head and neck squamous
cell carcinoma patients. The later word “screened” describes selection from an
already-diagnosed HNSCC source cohort, not a cancer-screening population.
Current official patient tables provide a complete cross-check:

- the Oropharyngeal-Radiomics-Outcomes CSV contains 492 unique subjects;
- the Head-Neck-CT-Atlas workbook contains 215 unique subjects;
- 80 subjects occur in both current files; and
- their union is exactly the 627-subject Collection cohort.

The historical Collection prose says 70 subjects overlap, but the current
official files themselves contain 80; the harvester audits the current-file
counts and requires the exact 492/215/80/627 relationship before using the
union. The radiomics CSV's long `TCIA Radiomics dummy ID...` columns are
recognized as subject identifiers. `SCC` histology is decoded to
`Head and Neck Squamous Cell Carcinoma`, and patient-level subsite, stage,
vital status, age at diagnosis, and follow-up fields are mapped where present.

HNSCC imaging is controlled access and therefore absent from IDC's public
imaging index. Once the exact official clinical union check passes, those 627
TCIA PatientIDs are marked as the Collection's image-linked cohort with
`imaging_source = 'tcia_official_clinical_union'`; this linkage does not grant
access to the controlled images. The Collection diagnosis fallback is allowed
only for subjects in that validated union. In the current files, 215 subjects
have direct SCC histology and the remaining 412 receive the auditable
Collection-scope HNSCC diagnosis; all 627 have patient-level primary site,
stage, and vital status, while 215 have histologic grade.

`CT COLONOGRAPHY` remains in the screening review queue because its three
official polyp-status workbooks cover only 345 of 825 imaging subjects. The
patient-level transformation uses the ACRIN 6664 histology key:

- histology codes 1–9 are malignant carcinomas;
- codes 12–16 are adenomatous/precancerous lesions, not invasive cancer;
- codes 10, 11, and 17 are benign or normal findings;
- codes 88 and 98 remain indeterminate; and
- subjects appearing only in the official “No polyp found” workbook receive
  `primary_diagnosis = 'Non-Cancer'` and
  `screening_result = 'No polyp found'`.

For the current official files this yields 3 malignant subjects, 68 with
adenomas, 23 with benign/normal histology, 242 negative-screening subjects, and
9 indeterminate subjects. The 480 imaging subjects absent from all three
spreadsheets remain without a diagnosis. If a subject occurs in both the
no-polyp list and a coded workbook, coded histology takes precedence; an
Other/Not-applicable code prevents a negative diagnosis. Exact lesion values
remain in `lesion_histology` and `lesion_histology_code` long-form facts.
The source page is
`https://www.cancerimagingarchive.net/collection/ct-colonography/`.

`EA1141` also remains permanently in the screening review queue, even if
future Collection prose no longer contains the word `screening`. Its official clinical
ZIP supplies patient-level resolution for nearly the entire 500-subject imaging
cohort. The ZIP contains seven CSV tables and seven PDF dictionaries. The
harvester recognizes `SUBJECT_DE` as the patient identifier, decodes baseline
age/sex/race/ethnicity, and uses `YEAR0_SENSSPEC_REFSTD` as the cohort-wide
screening classifier. Numeric `SUBJECT_DE` values are joined to TCIA imaging
IDs by the documented collection prefix (`ea1141-<SUBJECT_DE>`):

- code `1` is positive and code `0` is negative;
- `R` means withdrawn and `M` means missing;
- malignant MRI/tomosynthesis lesion outcomes and their detailed pathology
  determine the positive subject's `primary_diagnosis`;
- surgical tumor grade is preferred over core-biopsy grade when available; and
- negative subjects receive `primary_diagnosis = 'Non-Cancer'`, while withdrawn
  or missing subjects remain unclassified.

For the current official files this yields 8 positive subjects, 487 negative
subjects, 4 withdrawn subjects, and 1 subject with missing outcome data. All 8
positive subjects have resolved malignant pathology; the 5 withdrawn/missing
subjects receive no diagnosis and produce a build warning. The 6- and 12-month
`FUP_*_CANCER` fields must not be interpreted alone: their N/A code also covers
subjects already diagnosed after baseline screening. The source page is
`https://www.cancerimagingarchive.net/collection/ea1141/`.

Outside that explicit review gate, Collection-level site inference is still
suppressed for any subject that lacks either a patient-level diagnosis or an
eligible single Collection diagnosis. This prevents a mixed screening
Collection with a `Non-Cancer` label from assigning a disease site to subjects
whose screening outcome is unknown.

`Hungarian-Colorectal-Screening` remains permanently in the screening review queue, but
its official 200-row clinical CSV provides patient-level age, sex, and
`ICD10_health_status`. Its generic `ID` column is accepted only for this
Collection. Before those rows are exposed as image-linked clinical subjects,
the harvester requires their IDs to match exactly the 200 patients and 200
slides in the PathDB snapshot.

The Collection page explains that the first four characters follow
international ICD-10, while later characters may be Hungarian or
Semmelweis-specific extensions. The harvester therefore preserves the full
source code and normalizes only its stable three-character WHO category:

- `C18`, `C20`, and `C76` are malignant categories;
- `D12`, `K52`, `K62`, and `K63` are non-malignant diagnosed findings; and
- `R89` is an abnormal specimen finding without a diagnosis, so it remains
  indeterminate and does not receive a primary diagnosis or site.

The current official file contains 39 malignant subjects, 147 subjects with
non-malignant findings, and 14 indeterminate `R89` subjects. All 200 receive
`icd10_code`, `icd10_category`, and `screening_result`; 186 receive an exact
category-level `primary_diagnosis`. The single Collection label
`Colorectal Cancer` is not used to overwrite the non-malignant findings or fill
the 14 indeterminate subjects. A build warning preserves the unresolved count,
and a changed or incomplete official/PathDB ID relationship prevents cohort
promotion and raises a separate warning.

`IvyGAP` uses a TCIA-linked external clinical source rather than a clinical
file hosted by TCIA. Each scheduled build fetches the Allen Institute
`tumor_details.csv` and validates its identities against TCIA's current
General Commons imaging manifest:

- Allen currently contains 42 tumor rows from 41 patients;
- the TCIA manifest contains 5,223 imaging-file rows for 39 participants;
- stripping the surgery/tumor suffix from Allen `tumor_name` matches every one
  of the 39 TCIA Participant IDs;
- 40 Allen tumor rows match TCIA because `W22` has separate primary and
  recurrent tumors; and
- `W27` and `W28` are Allen-only and are excluded from the clinical SQLite.

The 40 matched tumor rows are preserved at their native tumor grain. Common
patient fields are normalized according to Allen's technical white paper:
`age_in_years` becomes `age_at_diagnosis`, `survival_days` becomes
`overall_survival_days`, and `initial_kps` retains its 0–100 scale.
`molecular_subtype`, `extent_of_resection`, `surgery_status`,
`mgmt_methylation`, and `egfr_amplification` remain long-form tumor-level
facts. This yields age, initial KPS, resection extent, and surgery status for
all 39 TCIA subjects; molecular subtype for 34, MGMT methylation for 38, EGFR
amplification for 30, and overall survival for 30.

The Collection description's `screen*` matches refer to experimental
gene-expression screens, not cancer screening. IvyGAP is therefore an
evidence-backed curated resolution: all 39 manifest-linked subjects receive
the auditable Collection-scope `Glioblastoma` diagnosis and `Brain` site.
The identity audit and coverage counts are stored in
`clinical_meta.ivygap_allen_clinical_result`. Matching the manifest establishes
cohort identity only; it does not authorize access to the controlled images.

`LDCT-and-Projection-data` publishes one open clinical package containing
three nested ZIPs. The harvester descends those archives and promotes the
reviewed `Case` column from the abdomen, chest, and neuro workbooks. In the
current package this preserves 361 abdomen rows for 75 `L` cases, 101 chest
rows for 52 `C` cases, and 89 neuro rows for 52 `N` cases. Abdomen and chest
retain their public IDC imaging links. Neuro images are hosted in General
Commons, so each neuro clinical row must match the public controlled-metadata
SQLite by the exact `(Case, SeriesUID)` pair before it is image-linked. The
current 89 neuro rows all match; the larger 99-subject General Commons imaging
cohort does not imply clinical values for its 47 cases absent from the open
workbook. Raw workbook values remain in `clinical_rows.row_json`.

The abdomen, chest, and neuro workbooks are lesion-grain tables. Their
`Diagnosis`, `Complete_Diagnosis`, `Final_Diagnosis`, `Histology`, and
`Progression` values are therefore retained as long-form `lesion_*` facts with
the source lesion ID and Series UID in provenance. They do not populate the
scalar participant-level `primary_diagnosis` or `progression` columns. When
lesions for one participant have different values, the alternatives remain
visible through the fact and conflict views instead of selecting an arbitrary
participant-level winner.

`VICTRE` is handled as a synthetic mixed cohort, not as 2,994 breast-cancer
patients. IDC DICOM metadata supplies one image-linked row per virtual subject.
The digital-mammography `SeriesDescription` encodes `pc` (signal absent) or
`pcl` (lesion present) and the phantom density class. Each scheduled clinical
rebuild also fetches the four small FDA DIDSR
[`VICTRE/Locations`](https://github.com/DIDSR/VICTRE/tree/master/Locations)
archives. Their signed phantom seeds are matched by absolute value to the
positive TCIA PatientIDs, and lesion flag `0`/`1` counts are retained as
`microcalcification_count` and `spiculated_mass_count`.

In IDC v24 this yields 1,050 signal-absent subjects classified `Non-Cancer`,
1,943 lesion-grounded subjects classified `Breast Cancer` at the `Breast`
site, and one signal-present subject (`552148544`) whose FDA location file is
empty. That last diagnosis is intentionally withheld and emits
`victre_signal_location_conflict`. All subjects retain
`subject_type = 'Synthetic breast phantom'`, DICOM sex, breast density,
lesion status, and
screening result. The single Collection-level `Breast Cancer` and `Breast`
labels are permanently in patient-level-only mode for VICTRE; they cannot fill
the negative or unresolved phantoms, even if future WordPress prose no longer
contains a `screen*` term. Coverage and the unresolved identity are
stored in `clinical_meta.idc_clinical_result` under `victre`.

## Main views

- `agent_clinical_subjects`: one resolved row per image-linked TCIA subject.
- `agent_clinical_all_subjects`: every resolved source subject, including
  official clinical-only participants without linked imaging.
- `agent_clinical_facts`: long-form sourced facts with priority and provenance.
- `agent_clinical_conflicts`: concepts with more than one nonblank value.
- `agent_clinical_dataset_summary`: subject, concept, source, conflict, and
  clinical-only coverage by dataset.
- `agent_clinical_source_tables`: IDC table inventory, row counts, subject
  counts, image-linked subject counts, and ingest status.
- `agent_clinical_dictionary`: IDC column labels and coded-value dictionaries.
- `agent_clinical_source_dictionary`: reviewed dictionaries shipped inside
  official TCIA clinical workbooks, with source and row provenance.
- `agent_clinical_longitudinal_observations`: visit-, scanner-, and file-level
  observations that must not be collapsed into patient-level conflicts.
- `agent_clinical_imaging_subjects`: the subject allowlist derived from IDC
  imaging plus a legacy IDC/DICOM seed.
- `agent_clinical_dataset_inferences`: Collection-label eligibility, rejection
  reason, screening signal, review flag/reason, candidate-subject count, and
  applied- and suppressed-subject counts.
- `agent_clinical_dataset_relationships`: WordPress-confirmed Analysis Result
  to source Collection relationships, target-ID coverage, exact PatientID
  matches, inherited-fact counts, evidence, and status.

The resolved subject views include common concepts such as sex, race,
ethnicity, age at diagnosis, age at enrollment, age at imaging, age at
treatment/operation, diagnosis,
primary site, stage, grade, vital status, survival intervals, recurrence,
progression, response, and screening result. Dataset-specific columns that are
not mapped remain in `clinical_rows.row_json`.

For `Yale-Brain-Mets-Longitudinal`, the workbook Data Dictionary is preserved
in `agent_clinical_source_dictionary`; `age_at_Imaging (years)` is exposed as
the patient fact `age_at_imaging_years`, and all 57,580 rows from
`Clinical_data`, `Acquisition_data`, and `image_acquisition_parameters` are
available through `agent_clinical_longitudinal_observations`. Study datetime,
scanner vendor/model/site, magnetic field strength, 2D/3D acquisition, sequence
availability, file name/class/tags, slice measurements, and MR timing parameters
remain row-grain observations so expected changes between visits are not
reported as contradictory patient facts. The resolved subject summary uses the
minimum accepted imaging age as baseline and does not classify expected
longitudinal age changes as conflicts. The public non-DICOM detail artifact
also joins the file-level and study-level values to NIfTI assets by exact file
name plus patient/study datetime.

For `BCBM-RadioGenomics`, the official clinical and radiomics workbooks use
268 patient-plus-scan identifiers. A reviewed dataset-specific mapping removes
only the final numeric scan suffix to yield 165 patient IDs; every raw scan ID
and source row remains available in `clinical_rows` and
`agent_clinical_longitudinal_observations`. The clinical workbook contributes
268 `scanner_clinical_scan` observations. The radiomics workbook contributes
2,825 `segmentation_radiomics` observations with 107 feature columns. The
public non-DICOM artifact joins 2,774 rows by exact filename and 47 by a unique
reviewed punctuation-normalized filename, covering all 2,821 published masks.
Four workbook rows without a current public mask remain explicit source-side
QC exceptions rather than being discarded.

For `Brain-TR-GammaKnife`, numeric `unique_pt_id` values in the official
workbook are projected to the controlled Collection identifiers by the reviewed
`number -> GK_NNN` rule. All raw identifiers remain in row provenance. The
course sheet contributes 76 `radiotherapy_course` observations for 47 patients;
the lesion sheet contributes 244 `lesion_followup_outcome` observations and
preserves its source NRRD lesion name without asserting that the named file is
currently retrievable.

For `ReMIND`, official `Case Number` values are projected by the reviewed
`number -> ReMIND-NNN` rule. The workbook contributes 114 direct patient rows,
and all 32 source dictionary fields are retained. Age is represented as age at
treatment/surgery, not age at imaging. Molecular marker missingness remains
source-faithful; blank IDH, MGMT, and 1p/19q cells are not filled or inferred.

For `TCGA-LGG-Mask`, the official clinical CSV contributes 188 direct patient
rows keyed by `Tumor`. TCGA barcodes are normalized to uppercase. Duplicate
source headers are preserved losslessly with `__2` suffixes instead of allowing
the second value to overwrite the first; this applies to both
`neoplasm_histologic_grade` and `IDH/1p19q Subtype`. The reviewed cohort pattern
promotes all 188 rows to image-linked Analysis Result participants. The
curator-reviewed `TCGA-EZ-7264A` typo decision is used by the VASARI non-DICOM
crosswalk; the clinical CSV itself contains canonical TCGA barcodes.

For `CPTAC-Glioblastoma-CODEX`, the official workbook distinguishes parent
patients from specimen/timepoint labels such as `-TP`, `-TR1`, and `-NAT`.
`UPENN-GBM_PatientID` and `CPTAC-GBM_PatientID` provide the source-supported
parent IDs, including the two three-patient composite slides. Participant
Inventory therefore exposes 12 patients, retains all raw specimen/composite
identifiers in file links and provenance, and associates the workbook with all 12
rather than only the nine patients also returned by CDA.

For ACRIN-6698 specifically, `age` is stored as
`age_at_enrollment_years`, `SBRgrade` as `grade`, and `pcr` as `response`.
`Ltype` remains losslessly available in `clinical_rows.row_json`.
For EA1141, `AGE` is stored as `age_at_enrollment_years`; coded demographic
fields are decoded from the official dictionaries. Lesion outcome, detailed
pathology, and grade codes remain available as long-form facts in addition to
the resolved diagnosis/site/grade fields. Every original CSV column remains
losslessly available in `clinical_rows.row_json`.
For ACRIN-FMISO-Brain, official `A0.csv` case number `cn` is expanded to the
zero-padded TCIA PatientID and `entryage` is stored as
`age_at_enrollment_years`.
For Colorectal-Liver-Metastases, official `Age` is stored as
`age_at_treatment_years` because the source dictionary labels it age at
operation; sex and vital-status codes are decoded from that same dictionary.
For `Hungarian-Colorectal-Screening`, `Age` is stored as
`age_at_imaging_years`, and the original locally extended ICD-10 value remains
available in both `icd10_code` and `clinical_rows.row_json`.
For `IvyGAP`, `W22` intentionally retains two source rows. Conflicting
tumor-level molecular subtype and surgery-status values remain visible rather
than being collapsed into one falsely singular patient value.

Use `primary_diagnosis_is_inferred` and `primary_site_is_inferred` in the
resolved subject views to distinguish dataset-scope fallbacks. Long-form facts
also expose `evidence_scope = 'dataset'` and `is_inferred = 1`; patient-level
facts use `evidence_scope = 'patient'` and `is_inferred = 0`.

For CPTAC cases where the CDA observation site and IDC primary site differ,
the build uses GDC's case-level `primary_site` when the submitter ID uniquely
matches one case in CPTAC-2 or CPTAC-3 and that case has one usable site. GDC
case and project identifiers are recorded with the fact. The CDA value remains
in long-form facts as `observed_anatomic_site`, with the source row intact.
Existing Analysis Result links can inherit the resolved primary site from the
Collection.

For reviewed TCGA cases where the CDA and IDC stage summaries disagree, the
subject views expose `clinical_stage` and `pathologic_stage` separately.
The comparison uses both reported stage fields from the preferred IDC source.
Either field can trigger review when it differs from the generic CDA stage.
Each field requires agreement between the typed IDC value and the single GDC
diagnosis record labeled primary for the exact project and submitter ID.
Unverified fields remain empty in the summary. The original CDA `stage`
stays available as untyped evidence, and typed IDC values remain in long-form
facts. Analysis Results inherit the verified fields through their existing
Collection links.

IDC clinical rows retain their published identities when the source table,
participant, and complete raw record match. New rows derive their identities
from those same fields and an occurrence number for identical duplicates.
Current source positions remain visible in provenance. The release gate
ignores a position change on an otherwise identical IDC fact with the same
ID.

For reviewed TCGA cases with conflicting CDA and IDC vital statuses, the
summary uses the GDC demographic status from the exact project and submitter
ID match. CDA and IDC source facts remain available. A days-to-death interval
is resolved when IDC and GDC both report death and agree on the interval.
Disputed intervals remain visible as source facts with provenance and have
no resolved summary value. An IDC Alive → GDC Dead correction does not
introduce an interval by itself.

For the reviewed TCGA-KIRC Male/Female discrepancy, the summary uses the
exact GDC case's explicit `demographic.sex_at_birth` value when it confirms
Female. CDA's conflicting observation and IDC's original value remain
available with provenance. The confirmed value can be inherited through the
existing Collection participant links.

Subject identity remains scoped by `(short_title, subject_id)`. An Analysis
Result can inherit stable patient facts from a source Collection only when
both of these gates pass:

1. WordPress explicitly names that Collection in the Analysis Result's
   `source_collections` prose or scopes one of the result's own downloads to
   the Collection short title; and
2. the normalized PatientID matches exactly in the Analysis Result and source
   Collection.

Program-wide related-Collection lists, title similarity, and cohort-level
subject counts do not authorize inheritance. Only matching target subjects are
backfilled; unmatched source-cohort patients are never copied. Direct target
facts from official files, IDC, CDA, or DICOM outrank inherited facts.
Inherited facts use `evidence_scope = 'patient_inherited'` and retain the
relationship, source Collection/PatientID, original source, and original fact
IDs in provenance. `age_at_imaging_years` is not inherited because it belongs
to a particular acquisition. Review `agent_clinical_dataset_relationships`
and `agent_clinical_conflicts` before analysis.

`TCGA-Breast-Radiogenomics` uses the official row's full
`bcr_patient_barcode` as its subject identifier rather than the abbreviated
four-character `patient_id`; this permits exact, auditable matches to
`TCGA-BRCA` while leaving blank or unmatched rows uninherited. Its 334-row
clinical workbook is not itself a cohort manifest. Result membership is the
exact intersection of the 91 barcodes in the result-owned radiomics workbook
and the 100 barcodes in the result-owned molecular-assay workbook, which must
equal the WordPress count of 84 before those rows are promoted as image-linked
Analysis Result participants.

CDA rows are imported only when both their dataset short title matches a
visible current TCIA dataset and their subject identifier is present in the
TCIA imaging allowlist or a direct official clinical artifact. Do not retain
placeholder, unmatched, hidden, or non-TCIA CDA projects. DICOM seed rows
themselves establish imaging presence.

## IDC clinical model

`clinical_index` is a dictionary, not a patient table. Each row describes one
column in one collection-specific clinical table. Fetch the patient/source
rows with `IDCClient.get_clinical_table(short_table_name)`.

The tables are heterogeneous and retain their collection-specific grains. A
participant table may have one row per participant while cancer, screening, or
abnormality tables may have multiple rows per participant. Preserve those
source rows in `clinical_rows`; use the resolved views only for convenient
patient-level discovery.

Some IDC analysis/QA tables accompany more than one collection. Partition a
shared table by each collection's imaging `PatientID` allowlist; never copy the
entire shared table into every associated collection.

Join IDC clinical rows to imaging with:

```text
clinical.<table>.dicom_patient_id = index.PatientID
```

Do not silently discard official clinical-only rows. Preserve them in
`clinical_rows` and `agent_clinical_all_subjects`, set `has_imaging = 0`, and
exclude them from the default `agent_clinical_subjects` view.

### NLST v24 validation baseline

The first IDC validation established:

- CDA: 449 NLST subjects.
- All 449 occur in `nlst_prsn`, `nlst_canc`, and IDC imaging.
- `nlst_prsn`: 53,452 participants, 26,410 linked to IDC imaging.
- `nlst_canc`: 2,150 cancer records for 2,058 participants, including 1,217
  participants linked to IDC imaging.
- The five NLST clinical tables contain 339,273 source rows.
- CDA sex agrees with the IDC participant table for 437/449 subjects and
  conflicts for 12; apply source precedence rather than silently merging.

Treat these as regression expectations for IDC v24, not timeless constants.

NLST receives a dataset-scoped harmonization pass after IDC ingestion, including
when the source rows were incrementally reused from a prior compatible build.
The raw codes remain in `clinical_facts.value_text` and
`clinical_rows.row_json`; only `value_resolved` and its normalized filtering
key use the human-readable value.

- `nlst_prsn.can_scr = 0` uses the official dictionary meaning `No Cancer` and
  resolves `primary_diagnosis` to TCIA's canonical `Non-Cancer` label. It does
  not create a primary site. All recognized `can_scr` values are also retained
  as `screening_result` facts.
- `nlst_canc.de_type` and `lc_morph` use audited NCI SEER ICD-O-3 morphology
  preferred terms for every morphology code observed in the current image-linked
  NLST cohort. `lc_topog` uses the corresponding human-readable ICD-O-3
  topography label. Equivalent codes from the two morphology columns therefore
  collapse to one filtering value, while diagnoses with different specificity
  remain distinct.
- The committed reviewed Analysis Result participant inventory supplies the
  501 target PatientIDs for `LIDC-annot-NLST501`. Together with the explicit
  WordPress `NLST` relationship and exact normalized PatientID matching, this
  permits auditable patient-fact inheritance without copying unmatched NLST
  participants.

The ICD-O label source is NCI SEER's ICD-O-3 site/histology material:
`https://seer.cancer.gov/icd-o-3/sitetype.icdo3.20220429.pdf`. These labels
support discovery and filtering; the original NLST source values remain the
authoritative submitted evidence.

### Reviewed low-risk diagnosis and site harmonization

Apply broadly reusable display cleanup only when the normalized clinical value
is an exact match for one unique visible WordPress Collection label. This may
align capitalization and spelling (for example, `kidney` to `Kidney`), but it
must not replace a more specific diagnosis with a broader Collection label.
Thus `Lung Adenocarcinoma` remains distinct from `Lung Cancer`. Preserve the
submitted value in `value_text` and `clinical_rows.row_json`.

The following reviewed source-specific repairs occur before WordPress fallback:

- `HCC-TACE-Seg.Pathology` is tumor differentiation/biopsy status, not primary
  diagnosis. Reclassify populated differentiation values as `grade`, exclude
  `NOT STATED` and `No biopsy` as grade placeholders, and allow the Collection's
  single `Hepatocellular carcinoma` diagnosis and `Liver` site to fill otherwise
  missing participant fields. Evidence is the [TCIA Collection page](https://www.cancerimagingarchive.net/collection/hcc-tace-seg/)
  (reviewed HTML SHA-256
  `14e93dea4d5e0cdecbdee9904ac7524c839c1763bfa5837fdec5d99aab4914b2`)
  and its linked [clinical workbook](https://www.cancerimagingarchive.net/wp-content/uploads/HCC-TACE-Seg_clinical_data-V2.xlsx)
  (SHA-256
  `e9d2683dc907819aa08e4027e085854f46464bec834a09e80fc83b19a89e092b`).
  The workbook glossary explicitly describes Pathology as differentiation.
- `NSCLC-Radiomics.histology` maps `large cell` to `Large Cell Carcinoma` and
  `nos` to `Non-small Cell Lung Cancer, NOS`.
- reviewed FDG-PET-CT-Lesions diagnosis tokens map `lung_cancer`, `lymphoma`,
  and `melanoma` to readable labels. `NEGATIVE` remains unchanged pending a
  source-semantic review rather than assuming it means `Non-Cancer`.
- HNSCC `CUP` and `NOS` site values resolve to `Unknown Primary Site (CUP)` and
  `Head-and-Neck, NOS`; Head-Neck-PET-CT `unknown` resolves to
  `Unknown Primary Site`.
- VAREPOP-APOLLO `ESOPHAGEAL` and `THYMOMA` disease-site values resolve to
  `Esophagus` and `Thymus Gland`.

These mappings are restricted to the reviewed dataset and source column. They
are not global synonym rules and do not collapse values that differ in
specificity.

IDC clinical provenance records the logical data release separately from the
installed data-package version. Per-table source signatures use logical release,
dictionary, and verified table-content digests; package version remains
provenance and may conservatively trigger a reload, but cannot by itself change
fact identity or be treated as a clinical semantic change.

### WordPress fallback validation baseline

Against the full visible-TCIA IDC-only validation build and the July 2026 base
snapshot:

- 236 visible Collection records were evaluated.
- 204 Collections had one eligible diagnosis label and 208 had one eligible
  site label.
- The image-linked resolved view contained 50,903 subjects after fallback.
- 17,074 had a diagnosis, including 15,120 dataset-scope inferences.
- 50,717 had a primary site, including 49,459 dataset-scope inferences.

These counts measure metadata coverage, not patient-level diagnostic certainty.
Treat them as a regression baseline for that snapshot, not timeless constants.

## Local use

```bash
python scripts/tcia_v2_bundle.py install --profile research_detail
python scripts/tcia_clinical_metadata.py info --db cache/tcia-metadata-v2-latest/clinical_metadata.sqlite
python scripts/tcia_clinical_metadata.py validate --db cache/tcia-metadata-v2-latest/clinical_metadata.sqlite
```

Default files:

```text
cache/tcia-metadata-v2-latest/clinical_metadata.sqlite
```

MCP/REST deployments can override the query path with:

```bash
export TCIA_CLINICAL_METADATA_DB=/path/to/clinical_metadata.sqlite
```

## Maintainer refresh model

Use version-aware IDC and CDA refreshes plus incremental reuse of larger or
less transactional sources.

- Install the pinned native client (`cdapython==2.1.0`). Each scheduled build
  calls `release_metadata()`, hashes the normalized column/source release
  rows, and compares that value with `cda_release_fingerprint` in the previous
  clinical SQLite. When it is unchanged, CDA source rows are copied locally
  and no subject harvest runs. When it changes or no compatible prior artifact
  exists, exact TCGA imaging identifiers are harvested natively in batches of
  100 with `observation.*` and `treatment.*` expansions.
- If the CDA release check or refresh fails and a schema-compatible prior
  artifact exists, reuse the prior CDA sources and record
  `cda_refresh_failed_previous_reused`. A first build without a prior artifact
  fails instead of silently publishing an empty CDA layer.
- Legacy DICOM fallback rows may still be bootstrapped with
  `--legacy-seed-db`; that option is no longer the normal CDA ingestion path.
- On every run, inspect the current IDC version. Reuse all IDC clinical tables
  when that version matches the prior snapshot. When it changes, fetch the
  complete `clinical_index` plus all collection tables and rebuild them
  atomically. Include both the IDC release (`v24`) and idc-index-data release
  (`24.2.1`) in the stored version key so patch releases also trigger refresh.
- Compare official TCIA clinical-download signatures on every run. Download
  and parse only new or changed artifacts and reuse unchanged patient rows.
- Recompute WordPress dataset-scope inference on every run from the fresh base
  snapshot. It is local and inexpensive; never carry it forward from a prior
  clinical SQLite.
- Include the complete inference/review audit in the clinical release
  fingerprint so new or changed review flags trigger a sidecar update.
- Use workflow dispatch with `refresh_all_clinical_downloads=true` for a
  periodic forced direct-artifact validation.
- Use workflow dispatch with `refresh_idc_clinical=true` to force a complete
  IDC clinical re-fetch without waiting for a new IDC version.
- Use workflow dispatch with `refresh_cda=true` to force a CDA re-harvest even
  when the release fingerprint is unchanged.

A complete IDC clinical refresh is small enough to rebuild rather than apply
row-level deltas. At the IDC v24 baseline, the complete clinical export was
about 7 MB compressed: 59 collections, 174 collection-table mappings, 399,251
source rows, and 5,756 dictionary rows. The visible TCIA snapshot allowlist
matched 57 collections, 170 collection-table mappings, 391,854 rows, and 5,696
dictionary rows; two IDC collections were correctly excluded because they did
not match a visible TCIA WordPress record. Prefer a full version-pinned rebuild
when IDC changes.

The audit-rich SQLite is much larger than the source Parquet because it stores
row JSON, normalized facts, indexes, and resolved subjects. The NLST-only v24
validation produced about 388 MB uncompressed and 78 MB gzip-compressed in
roughly 73 seconds; same-version IDC reuse plus CDA merge completed in about
15 seconds. This remains practical for a GitHub release rebuild when IDC
changes, but reinforces reusing the prior sidecar on routine scheduled runs.

The full visible-TCIA IDC build produced about 491 MB uncompressed and 92 MB
gzip-compressed in roughly 88 seconds.

A complete CDA harvest is large and periodic rather than transactional. The
existing prototype contains roughly 182,000 raw CDA rows and produces a
hundreds-of-megabytes SQLite before normalization. Repeating that full query
on every daily refresh adds service load and failure modes without a
corresponding freshness benefit.

Official TCIA clinical artifacts are roughly 130 current download records, but
ZIP/XLS variation and occasionally unchanged URLs favor signature reuse plus
periodic forced validation.

## Parsing and quality limits

The direct harvester reads CSV, TSV, XLS, XLSX, and supported tables inside
bounded nested ZIP files. It uses conservative subject-column and common-concept aliases. Tables
without a recognizable subject identifier are retained as warnings rather
than being guessed into patient rows. IDC tables use their explicit
`dicom_patient_id`, `clinical_index.column_label`, and `values` mappings.
Extend concept aliases only after inspecting the official dictionary or source
table.

Use `clinical_downloads.ingest_status`,
`clinical_idc_tables.ingest_status`, `clinical_build_warnings`, source counts,
conflict counts, and `agent_clinical_dataset_inferences` as release QA. A
successful SQLite integrity check does not imply that every heterogeneous
clinical table was semantically harmonized or that a dataset-scope inference
is a confirmed patient observation.

Official download acquisition and table ingestion are reported separately.
`fetch_failed` means the authoritative artifact could not be retrieved and
degrades stable-release source health. `ingest_failed` means the artifact was
retrieved but its format or contents could not be converted into supported
patient rows; it remains an explicit coverage warning and count in the clinical
manifest, but is not misreported as an upstream availability failure.

### December 2026 primary-site review

The [reviewed case list](cda-december-2026-primary-sites.json) applies to 381
dataset-scoped subjects on the specified CDA release. The build verifies a
sorted multiset of raw observation hashes per subject, independent of row
numbers. For these cases CTDC diagnosis `primary_disease_site` or PDC case
`primary_site` supplies the summary. The original CDA `observed_anatomic_site`
remains in clinical facts for observation-level queries. It may describe a
sample, recurrence or metastasis. A changed observation or new competing
direct source requires review. The archive rules below cover the remaining cases.

### Archive primary sites

The clinical builder keeps CDA observed anatomy in searchable facts, separate
from the primary site. It applies the same separation when reusing prior
artifacts. AURORA sample locations contribute to primary site only when
explicitly labeled Primary. Dataset labels remain marked as inferred wherever
the existing fallback policy permits them.

The [case evidence](primary-site-evidence.csv) records dataset-scoped matches
to CTDC primary disease sites, GDC and PDC case primary sites, and IDC
comparisons. The December 2026 comparison used CTDC diagnosis records from
December 21 and GDC and PDC case lookups from December 22. Preserve the source
IDs, raw labels and diagnosis origins when refreshing the evidence. Match the
same project and submitter, compare all applicable providers, and retain
multiple concordant PDC record IDs. A general region, episode-specific
topography or observed anatomy does not by itself contradict a primary site.

The build rechecks CPTAC GDC case identity and site online when official
fetching is enabled. Other comparisons use the pinned evidence. New participants
without an explicit match receive no site from observed anatomy. A changed IDC
assertion that disagrees with the reviewed comparison stops the build. A
review hold retains both facts in the conflict details and omits the resolved
primary site. Recheck both source records before lifting a hold.

The [approved primary-site resolutions](reviewed-primary-site-conflicts.json)
supersede the initial holds in the comparison evidence. They select GDC for
three TCGA-OV cases and the May 2024 TCIA workbook for HNSCC-01-0193. The
builder checks both source rows and their field values before selecting the
approved source. Row numbers and retrieval order do not affect the decision.
Both assertions remain available in the clinical conflict details.

### Vital status and death intervals

The [CPTAC review table](cptac-vital-status.csv) separates approved demographic
decisions from unresolved observation conflicts. The December 22 comparison
uses GDC and PDC demographics, matched by project, participant and case IDs.
The six approved records use the explicit GDC demographic, corroborated by
the recorded PDC status. The online build checks the current GDC demographic
identifier and status. Offline builds use the reviewed evidence. Changed,
missing or duplicate live records stop reuse of the decision.

When competing CDA observations would decide the summary, retain a pending
baseline only if that value is still present. Without a baseline or a stronger
source, leave the conflict unresolved. Diagnosis text and evidence order do
not decide the outcome. Retain the source observations and their provenance.
The approved status decisions do not populate days to death. A follow-up
interval must never be substituted for a death interval.

Reviewed CPTAC death intervals are separate approvals in
`cptac-death-intervals.json`. Require the approved Dead demographic for the
same collection and participant, a diagnosis index date and a matching
explicit GDC interval corroborated by the recorded PDC evidence. A changed
live demographic, index date or interval requires review. Offline builds use
the pinned evidence. Keep earlier values and follow-up discrepancies visible
in clinical QC under `reviewed_cptac_death_interval`.

For concordant CPTAC batches, pin all matching PDC case IDs per participant.
Multiple PDC records do not create extra participants. Approve vital status
and death intervals independently. Leave unapproved intervals out of the
demographic import. Only decisions with earlier conflicting evidence generate
a historical discrepancy warning. Analysis results inherit the approved values
through the existing collection and participant crosswalk.

In the interval reference, an omitted decision means `use` for earlier approvals.
A `hold` records the reported day and reason for exclusion. It keeps the
participant's Dead status, suppresses fallback death intervals in the collection
summary and records an accepted QC finding under `held_cptac_death_interval`.
Negative values are allowed only as held evidence. A reviewed zero is a valid
day and must remain distinct from a missing value.

Single-repository exceptions use `use_single` and the exact evidence in
`cptac-single-repository.json`. Keep repository, case, project, demographic
and index date together. A duplicate PDC project with no index does not
override an explicit Diagnosis index for the same reviewed interval.
With no confirmed index, keep the number in the QC evidence only. Live GDC
checks reject a changed GDC demographic or a new match for a PDC-only case.
PDC evidence is pinned and requires a separate source refresh. No general
single-repository precedence rule applies to unreviewed cases.

### Missing CMB vital statuses in December 2026

The December [review manifest](cda-december-2026-resolutions.json) retains
102 September 24 CTDC vital-status observations under `cda_review_history`.
The date identifies the extraction, not a new follow-up. The retained status
describes the earlier observation only. A December status from any source,
a missing CTDC participant link or a mismatch in the historical evidence
blocks the decision. Each retained value requires its exact historical fact
and source row from the predecessor or a prior replay. These decisions are
scoped to the reviewed December CDA fingerprint and do not apply automatically
to future releases.

### Historical CMB treatment events

The December review retains 21 September CTDC treatment rows for 10 CMB
participants as evidence only. The manifest binds all fields on each row to
the same source hash. Keep the original row links when reading the history.
Historical treatment facts do not supply a participant-level treatment type,
agent or anatomical site. A returning treatment fact, changed CTDC identity
or missing historical field requires another review.

### Reviewed CPTAC-SAR outcomes

The December manifest pins PDC case and demographic identifiers for 36
participants. Match CDA vital status and, for the six deaths, cause of death
by collection, participant, project and value. Row order does not select the
outcome. The six death intervals come from PDC demographic days to death
relative to Diagnosis. Follow-up is a consistency check only. A missing or
conflicting outcome, a changed PDC case link or a follow-up beyond death
blocks the reviewed selection. These decisions apply only to the reviewed CDA
release. The PDC evidence is pinned to the reviewed extract.

### December CDA replacements

The December resolution manifest records 35 accepted changes, nine retained
morphologies and 334 fields kept only on their individual events. A reviewed
field mapped to `None` has no summary winner. Its source rows and facts remain
available. Earlier links absent from the current event data are retained as
dated review history. The two reviewed race replacements retain the original
CTDC categories in the manifest.

The replacement evidence check compares the linked content as an unordered
collection, including duplicate counts and units. It ignores row numbers,
generated fact IDs and unrelated embedded tables on subject rows. A change
in value or event linkage requires another review. The decisions are scoped
to the reviewed CDA fingerprint, collection, participant and field.

### December CDA competing additions

The same evidence check keeps another 984 previously blank fields on their
events only. These cover therapeutic agents, treatment types and sites, ages
at observation and observation years for 407 CMB participants.

For study NCT04314401, the review manifest separately records 329 explicit
CTDC participantOverview enrollment ages in years. These populate only
`age_at_enrollment_years` and require corroborating CDA participant evidence.
The 139 CTDC surgery and radiotherapy records preserve original site wording
in `clinical_rows` under `ctdc_procedure`. Match by participant and procedure
name for comparison. Repeated procedures may have different sites, so record
IDs stay separate and no additional treatment facts are generated.

### December stage additions

The release-specific review keeps 489 CMB solid tumor stages as reported
by CTDC without inferring a system, type, edition or assessment date.
For 35 CPTAC-SAR participants, PDC identifies the stage as AJCC pathologic.
The generic stage summary retains the reported label. Its resolved source
and the underlying fact include a `stage_review` object with the upstream
field, study or case, diagnosis identifier and disposition. Twelve CMB-MML
observations remain available only as facts pending staging system
clarification. These decisions are separate from earlier stage holds.

### CMB observation years

CMB radiology dates are relative to registration anchored on January 1,
1960. The December manifest records IDC v26 study years by participant
and imaging context. Keep a normalized radiology year or competing years
on the observations only, without selecting a fallback year. The 325
reviewed summaries include 31 new and 294 previous values. The 212 single
slide-only summaries remain unchanged. This check uses reviewed modality
evidence and the CDA release fingerprint, with no global year cutoff.
See [TCIA date handling](https://www.cancerimagingarchive.net/collection/cmb-lca/).

### December CDA single-value additions

The reviewed manifest binds 2,475 decisions to their unordered source
records. It accepts 1,842 values and keeps 365 treatment and procedure
fields on events. It holds 116 morphologies and 63 sex-at-birth fields.
Another 89 generic observation ages stay on events, with explicit CTDC
enrollment ages in years imported separately. This brings reviewed CTDC
enrollment ages to 418 and original procedure records to 275.

Fact provenance includes `addition_review` with the disposition and supporting
source details. Accepted summaries also expose this object in resolved sources.
It preserves grade codes and the individual race categories. For MSB-08642,
use the CTDC procedure site Ileum. The original CDA ilium mapping is flagged
as disputed in fact provenance and excluded from the participant summary.

### December evidence-only review

The reviewed snapshot retains 322 September facts as dated history for 179
diagnoses and 72 treatment fields. These records carry an `evidence_only`
provenance marker and cannot supply a participant summary or conflict.
The four unchanged regimen component sets and four unchanged site sets
require no duplicate facts. The review checks linked content independently
of row position. Each of seven additional CPTAC-CM holds binds both primary
AJCC pathologic stage observations and retains GDC in the summary, with
the competing PDC stage and case identifiers in `stage_review`.
