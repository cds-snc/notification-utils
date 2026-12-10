import pytest
from notifications_utils.data_rates_notice import (
    DATA_RATES_NOTICES,
    add_data_rates_notice,
    contains_link,
    contains_link_variable,
    split_data_rates_notice,
)


@pytest.mark.parametrize(
    "content",
    [
        "Go to https://canada.ca",
        "Go to http://canada.ca/en",
        "Go to example.com",
        "Go to www.example.com",
        "Visit WWW.EXAMPLE.COM.",
        "See canada.ca/en/services for details",
        "Apply at (forms.gc.ca)",
        "Visit travel.gc.ca or quebec.qc.ca",
        "Check status.example.org, then reply",
        "Book at my-clinic.health.ca:8443/book",
        "Download the app at notify.dev",
    ],
)
def test_contains_link(content):
    assert contains_link(content)


@pytest.mark.parametrize(
    "content",
    [
        "((url))",
        "((website_login))",
        "((link))",
        "((login))",
        "((site_web))",
        "((site_internet))",
        "((lien))",
        "((url_de_connexion))",
        "((lien_se_connecter))",
        "((anything_url)) world happiness",
        "((URL)) happy",
    ],
)
def test_contains_link_variable(content):
    assert contains_link_variable(content)
    assert contains_link(content)


@pytest.mark.parametrize("content", ["((name))", "((opposite))", "website_login", "Please log in to the website"])
def test_does_not_contain_link_variable(content):
    assert not contains_link_variable(content)


@pytest.mark.parametrize(
    "content",
    [
        "",
        None,
        "Hello ((name))",
        "Email us at help@example.com",
        "Hello.World",
        "Meet Mr.Smith at 3 p.m., e.g. near St.John",
        "Version 1.5 costs $2.99",
        "Open report.pdf",
        "Your code is ABC.DEF123",
        "Please.do reply",
    ],
)
def test_does_not_contain_link(content):
    assert not contains_link(content)


@pytest.mark.parametrize("notice_key", DATA_RATES_NOTICES.keys())
def test_split_data_rates_notice(notice_key):
    content = f"Go to canada.ca\n\n{DATA_RATES_NOTICES[notice_key]}\n"
    assert split_data_rates_notice(content) == ("Go to canada.ca", notice_key)


@pytest.mark.parametrize(
    "content, expected",
    [
        (None, ("", None)),
        ("", ("", None)),
        ("Hello ((name))", ("Hello ((name))", None)),
        ("Data rates apply. Then something else", ("Data rates apply. Then something else", None)),
        ("Data rates apply.", ("Data rates apply.", None)),
        ("This message ends with a sentence: Data rates apply.", ("This message ends with a sentence: Data rates apply.", None)),
    ],
)
def test_split_data_rates_notice_without_notice(content, expected):
    assert split_data_rates_notice(content) == expected


@pytest.mark.parametrize("notice_key", DATA_RATES_NOTICES.keys())
def test_add_data_rates_notice(notice_key):
    assert add_data_rates_notice("Go to canada.ca  \n", notice_key) == (f"Go to canada.ca\n\n{DATA_RATES_NOTICES[notice_key]}")


@pytest.mark.parametrize("existing_notice_key", DATA_RATES_NOTICES.keys())
@pytest.mark.parametrize("notice_key", DATA_RATES_NOTICES.keys())
def test_add_data_rates_notice_replaces_existing_notice(existing_notice_key, notice_key):
    content = f"Go to canada.ca\n\n{DATA_RATES_NOTICES[existing_notice_key]}"
    expected = f"Go to canada.ca\n\n{DATA_RATES_NOTICES[notice_key]}"
    assert add_data_rates_notice(content, notice_key) == expected


@pytest.mark.parametrize("notice_key", DATA_RATES_NOTICES.keys())
def test_add_data_rates_notice_leaves_same_notice_unchanged(notice_key):
    content = f"Go to canada.ca\n\n{DATA_RATES_NOTICES[notice_key]}\n "
    assert add_data_rates_notice(content, notice_key) == content


@pytest.mark.parametrize("existing_notice_key", DATA_RATES_NOTICES.keys())
def test_add_data_rates_notice_preserves_notice_text_in_body(existing_notice_key):
    content = f"Data rates info: {DATA_RATES_NOTICES[existing_notice_key]} More information follows."
    expected = f"{content}\n\n{DATA_RATES_NOTICES['en']}"
    assert add_data_rates_notice(content, "en") == expected


@pytest.mark.parametrize("notice_key", [None, "none", "unknown"])
def test_add_data_rates_notice_without_notice(notice_key):
    assert add_data_rates_notice("Go to canada.ca", notice_key) == "Go to canada.ca"


@pytest.mark.parametrize("existing_notice_key", DATA_RATES_NOTICES.keys())
@pytest.mark.parametrize("notice_key", [None, "none", "unknown"])
def test_add_data_rates_notice_without_new_key_preserves_existing_notice(existing_notice_key, notice_key):
    content = f"Go to canada.ca\n\n{DATA_RATES_NOTICES[existing_notice_key]}"
    assert add_data_rates_notice(content, notice_key) == content


def test_add_data_rates_notice_preserves_natural_body_ending_with_notice():
    body = "Data rates apply."
    expected = f"{body}\n\n{DATA_RATES_NOTICES['fr']}"
    assert add_data_rates_notice(body, "fr") == expected


@pytest.mark.parametrize("notice_key", DATA_RATES_NOTICES.keys())
def test_add_then_split_data_rates_notice_round_trips(notice_key):
    content = add_data_rates_notice("Hello ((name))", notice_key)
    assert split_data_rates_notice(content) == ("Hello ((name))", notice_key)
