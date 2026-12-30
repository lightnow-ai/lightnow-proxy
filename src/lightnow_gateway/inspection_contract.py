"""Registry wire identifiers, evidence bounds and the local inspection interface."""

ENGINE_VERSION = 1
COVERAGE_PROFILE = "text-json-v1"
MCP_CONTENT_CAPABILITY = "mcp-tool-content.v1"

SENSITIVE_V6_CLASSES = (
    "email_address", "de_tax_id", "us_ssn", "payment_card", "iban", "es_nif", "uk_nino",
    "de_vsnr", "fr_nir", "fr_tax_id", "nl_bsn", "ca_sin", "ch_ahv", "at_svnr", "uk_nhs", "au_tfn",
)
SENSITIVE_V7_ADDITIONS = ("br_cpf", "it_codice_fiscale", "au_medicare")
SENSITIVE_V7_CLASSES = (*SENSITIVE_V6_CLASSES, *SENSITIVE_V7_ADDITIONS)
SENSITIVE_V8_ADDITIONS = ("passport_td3_mrz", "payment_card_verification_code")
SENSITIVE_V8_CLASSES = (*SENSITIVE_V7_CLASSES, *SENSITIVE_V8_ADDITIONS)
SENSITIVE_V9_ADDITIONS = ("de_vat_id", "de_kvnr", "de_td1_mrz")
SENSITIVE_V9_CLASSES = (*SENSITIVE_V8_CLASSES, *SENSITIVE_V9_ADDITIONS)
SENSITIVE_V10_ADDITIONS = ("de_w_idnr", "de_steuernummer", "de_passport_number")
SENSITIVE_V10_CLASSES = (*SENSITIVE_V9_CLASSES, *SENSITIVE_V10_ADDITIONS)
SENSITIVE_V11_ADDITIONS = ("be_nrn", "ie_ppsn", "pl_pesel")
SENSITIVE_V11_CLASSES = (*SENSITIVE_V10_CLASSES, *SENSITIVE_V11_ADDITIONS)
SENSITIVE_V12_ADDITIONS = ("at_tin", "se_personnummer", "fi_hetu")
SENSITIVE_V12_CLASSES = (*SENSITIVE_V11_CLASSES, *SENSITIVE_V12_ADDITIONS)
SENSITIVE_V13_ADDITIONS = ("us_itin", "mx_curp", "in_aadhaar", "jp_my_number", "cl_rut")
SENSITIVE_V13_CLASSES = (*SENSITIVE_V12_CLASSES, *SENSITIVE_V13_ADDITIONS)
SENSITIVE_V14_ADDITIONS = ("de_identity_card_number",)
SENSITIVE_V14_CLASSES = (*SENSITIVE_V13_CLASSES, *SENSITIVE_V14_ADDITIONS)
SENSITIVE_V15_ADDITIONS = ("de_ba_establishment_number",)
SENSITIVE_V15_CLASSES = (*SENSITIVE_V14_CLASSES, *SENSITIVE_V15_ADDITIONS)
SENSITIVE_V16_ADDITIONS = ("de_dguv_company_number",)
SENSITIVE_V16_CLASSES = (*SENSITIVE_V15_CLASSES, *SENSITIVE_V16_ADDITIONS)
SENSITIVE_V17_ADDITIONS = ("at_vat_id", "ch_uid")
SENSITIVE_V17_CLASSES = (*SENSITIVE_V16_CLASSES, *SENSITIVE_V17_ADDITIONS)
SENSITIVE_V18_ADDITIONS = ("de_driver_license_number",)
SENSITIVE_V18_CLASSES = (*SENSITIVE_V17_CLASSES, *SENSITIVE_V18_ADDITIONS)
SENSITIVE_V19_ADDITIONS = ("de_lanr",)
SENSITIVE_V19_CLASSES = (*SENSITIVE_V18_CLASSES, *SENSITIVE_V19_ADDITIONS)
SENSITIVE_V20_ADDITIONS = ("de_bsnr",)
SENSITIVE_V20_CLASSES = (*SENSITIVE_V19_CLASSES, *SENSITIVE_V20_ADDITIONS)
SENSITIVE_V21_ADDITIONS = (
    "phone_number", "date_of_birth", "postal_address",
    "ip_address", "location_coordinates", "mac_address",
    "vehicle_identification_number", "de_license_plate", "source_code",
    "de_icd10_gm", "medical_record_number", "payment_card_expiry",
    "ch_qr_reference", "iso11649_reference", "us_bank_account",
    "us_bank_routing", "uk_utr", "uk_chi",
    "us_mbi", "us_passport_number", "in_pan",
    "dk_cpr", "no_fodselsnummer", "cz_rc",
    "hr_oib", "ro_cnp", "pt_nif",
    "person_name",
)
SENSITIVE_CLASSES = (*SENSITIVE_V20_CLASSES, *SENSITIVE_V21_ADDITIONS)
INSPECTION_CAPABILITY = "sensitive-data-v21"
PROVIDER_CREDENTIAL_CLASSES = (
    "credential_anthropic", "credential_google", "credential_bitbucket",
    "credential_paypal", "credential_square", "credential_adyen",
)
CREDENTIAL_CLASSES = (
    "credential_aws", "credential_github", "credential_gitlab",
    "credential_openai", "credential_slack", "credential_stripe",
    *PROVIDER_CREDENTIAL_CLASSES,
)
CREDENTIAL_V6_ADDITIONS = (
    "credential_signed_storage_url", "credential_http_authorization", "credential_session_cookie",
    "credential_jwt", "credential_otpauth", "credential_npm",
    "credential_pypi", "credential_de_erezept", "credential_azure_devops",
    "credential_oauth_callback",
)
CREDENTIAL_DETECTOR_CAPABILITY = "credential-detectors-v6"
DATABASE_URI_DETECTOR_CAPABILITY = "credential-detectors-v2"
DATABASE_URI_CLASS = "credential_database_uri"
PRIVATE_JWK_CLASS = "credential_private_jwk"
CREDENTIAL_ASSIGNMENT_CLASS = "credential_assignment"
PERSONAL_RECORD_CLASS = "personal_record"
PERSONAL_RECORD_CAPABILITY = "personal-record-v1"
CONTENT_CLASSES = (*SENSITIVE_CLASSES, *CREDENTIAL_CLASSES, PERSONAL_RECORD_CLASS, DATABASE_URI_CLASS, PRIVATE_JWK_CLASS,
                   CREDENTIAL_ASSIGNMENT_CLASS, *CREDENTIAL_V6_ADDITIONS)
MAX_SCAN_SECONDS = 5
MAX_SCAN_STRINGS = 100_000


def valid_classes(value: object, *, available: tuple[str, ...] = SENSITIVE_CLASSES) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= len(available)
        and all(isinstance(item, str) and item in available for item in value)
        and len(set(value)) == len(value)
    )


def valid_term(term):
    """Strings are always literal. Only an explicit single-key object is a pattern."""
    if isinstance(term, dict) and term.keys() == {"regex"}:
        term = term["regex"]
    return isinstance(term, str) and 3 <= len(term.strip()) <= len(term) <= 128


def active_inspection_rules(*, block_pem_private_keys, block_api_credentials, blocked_terms, blocked_data_classes=()):
    # These are the exact existing detector conditions, not policy evaluation.
    return (
        (["pem_private_keys"] if block_pem_private_keys or block_api_credentials else [])
        + (["api_credentials"] if block_api_credentials else [])
        + (["confidential_terms"] if blocked_terms else [])
        + list(blocked_data_classes)
    )
