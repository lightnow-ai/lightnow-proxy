def test_extended_catalog_is_selectable_as_one_hundred_distinct_classes():
    from lightnow_gateway.inspection_contract import CONTENT_CLASSES, SENSITIVE_V20_CLASSES, valid_classes
    from lightnow_proxy.mcp_content import McpContentRules

    assert len(set(CONTENT_CLASSES)) == len(CONTENT_CLASSES) == 100
    rules = McpContentRules(
        block_pem_private_keys=False, block_api_credentials=False,
        blocked_terms=[], blocked_data_classes=list(CONTENT_CLASSES),
    )
    assert {"person_name", "credential_de_erezept", "credential_signed_storage_url", "source_code"} <= set(rules.blocked_data_classes)
    assert not valid_classes(["person_name"], available=SENSITIVE_V20_CLASSES)
