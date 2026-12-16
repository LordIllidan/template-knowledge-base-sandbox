from kb.domain.model import Principal


def test_principal_sees_documents_without_acl() -> None:
    assert Principal("u").can_see(())


def test_principal_sees_documents_shared_with_one_of_its_groups() -> None:
    principal = Principal("u", frozenset({"sales", "management"}))

    assert principal.can_see(("management",))
    assert not principal.can_see(("legal",))
