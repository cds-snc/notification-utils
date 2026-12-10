"""Data rates notice for SMS templates.

Canadian carriers require text messages that contain a link to include a data rates note.
The selected note is stored at the end of the template content.
"""

import re

DATA_RATES_NOTICE_NONE = "none"
DATA_RATES_NOTICE_DEFAULT = "none"
DATA_RATES_NOTICES = {
    "en_fr": "Data rates apply. Frais de données s'appliquent.",
    "fr_en": "Frais de données s'appliquent. Data rates apply.",
    "en": "Data rates apply.",
    "fr": "Frais de données s'appliquent.",
}
DATA_RATES_NOTICE_SEPARATOR = "\n\n"

# Phones also turn bare domains such as "example.com" into links. To avoid flagging typos like
# "Hello.World", only these endings count as a domain. Subdomains are matched too, so "ca" covers
# Government of Canada and provincial domains such as "forms.gc.ca" and "quebec.qc.ca".
LINK_TLDS = (
    "ca",
    "com",
    "org",
    "net",
    "app",
    "dev",
    "xyz",
)
_DOMAIN_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
LINK_REGEX = re.compile(
    r"https?://\S"
    # A bare domain that is not part of an email address, a longer word or a longer domain
    rf"|(?<![\w@.-])(?:{_DOMAIN_LABEL}\.)+(?:{'|'.join(LINK_TLDS)})(?![\w-])",
    re.IGNORECASE,
)
_LINK_VARIABLE_KEYWORDS = ("url", "website", "link", "login", "site", "lien", "connexion", "connecter")
_LINK_VARIABLE_REGEX = re.compile(
    rf"\(\([^)]*(?<![a-z0-9])(?:{'|'.join(_LINK_VARIABLE_KEYWORDS)})(?![a-z0-9])[^)]*\)\)",
    re.IGNORECASE,
)


def contains_link_variable(content):
    return bool(_LINK_VARIABLE_REGEX.search(content or ""))


def contains_link(content):
    content = content or ""
    return bool(LINK_REGEX.search(content) or contains_link_variable(content))


def split_data_rates_notice(content):
    """Return (body, notice_key) where notice_key is None if content does not end with a data rates notice."""
    stripped = (content or "").rstrip()
    # Check longest notices first so a bilingual notice is not mistaken for a single-language one
    for key, notice in sorted(DATA_RATES_NOTICES.items(), key=lambda item: len(item[1]), reverse=True):
        suffix = f"{DATA_RATES_NOTICE_SEPARATOR}{notice}"
        if stripped.endswith(suffix):
            return stripped[: -len(suffix)].rstrip(), key
    return content or "", None


def add_data_rates_notice(body, notice_key):
    notice = DATA_RATES_NOTICES.get(notice_key)
    if not notice:
        return body
    original_body = body
    body, existing_notice_key = split_data_rates_notice(body)
    if existing_notice_key == notice_key:
        return original_body
    return f"{body.rstrip()}{DATA_RATES_NOTICE_SEPARATOR}{notice}"
