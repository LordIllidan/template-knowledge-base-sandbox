from kb.application.tenancy import ALL_TENANTS, DEFAULT_TENANT, current_tenant, tenant_scope


def test_scopes_nest_and_restore_the_previous_tenant() -> None:
    assert current_tenant() == DEFAULT_TENANT

    with tenant_scope("acme"):
        assert current_tenant() == "acme"
        with tenant_scope(ALL_TENANTS):
            assert current_tenant() == "*"
        assert current_tenant() == "acme"

    assert current_tenant() == DEFAULT_TENANT
