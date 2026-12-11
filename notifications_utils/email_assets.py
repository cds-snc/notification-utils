"""Static images used by the default GC Notify email templates (FIP signature, wordmark, etc.).

The source files live in ``notifications_utils/static/email``. notification-terraform uploads them
to each environment's asset bucket (served from ``assets.<domain>``) under content-addressed names,
e.g. ``email-assets/gc-logo-en-1a2b3c4d5e.png`` (see ``aws/common/uploadS3Assets.tf``). Terraform
computes the same names, so the naming scheme here must stay in sync with it.

Because the name includes a hash of the file contents, changing an image automatically changes
its URL: no manual cache busting is needed, already-sent emails keep pointing at the image they
were sent with, and an environment only starts using a new image once it runs a version of this
package that references it.

Some recipients (for example Government of Canada departments) block images loaded from our asset
domain. For those, ``embedded_email_asset_urls`` points the templates at ``cid:`` references instead
and ``embedded_email_assets`` returns the image parts to attach to the email, so nothing is fetched
when the email is opened.
"""

import hashlib
from functools import lru_cache
from pathlib import Path

EMAIL_ASSETS_DIR = Path(__file__).resolve().parent / "static" / "email"
EMAIL_ASSETS_PREFIX = "email-assets"
DEFAULT_ASSET_DOMAIN = "assets.notification.canada.ca"
HASH_LENGTH = 10
# Terraform only uploads these extensions.
SUPPORTED_EXTENSIONS = {".gif", ".jpeg", ".jpg", ".png", ".svg"}
# Images shown with <img> that can be attached to the email instead of linked. The 1x1 background
# image is referenced from CSS, where cid: references are poorly supported, so it stays linked.
EMBEDDABLE_EMAIL_ASSETS = {
    "canada-logo.png": "image/png",
    "gc-logo-en.png": "image/png",
    "gc-logo-fr.png": "image/png",
}
EMBEDDED_CONTENT_ID_DOMAIN = "notification.canada.ca"


@lru_cache(maxsize=1)
def versioned_filenames() -> dict[str, str]:
    """Map each source filename to its content-addressed name, e.g. ``gc-logo-en.png`` -> ``gc-logo-en-1a2b3c4d5e.png``."""
    filenames = {}
    for path in sorted(EMAIL_ASSETS_DIR.iterdir()):
        if not path.is_file() or path.name.startswith("."):
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:HASH_LENGTH]
        filenames[path.name] = f"{path.stem}-{digest}{path.suffix}"
    return filenames


def email_asset_urls(asset_domain: str | None = None) -> dict[str, str]:
    """Map each source filename to its public URL on ``asset_domain``."""
    domain = asset_domain or DEFAULT_ASSET_DOMAIN
    return {name: f"https://{domain}/{EMAIL_ASSETS_PREFIX}/{versioned}" for name, versioned in versioned_filenames().items()}


def embedded_asset_content_id(name: str) -> str:
    """Content-ID for an embedded asset, e.g. ``gc-logo-en-1a2b3c4d5e.png@notification.canada.ca``."""
    return f"{versioned_filenames()[name]}@{EMBEDDED_CONTENT_ID_DOMAIN}"


def embedded_email_asset_urls(asset_domain: str | None = None) -> dict[str, str]:
    """Like ``email_asset_urls``, but embeddable assets point at ``cid:`` references to attached images."""
    urls = email_asset_urls(asset_domain)
    for name in EMBEDDABLE_EMAIL_ASSETS:
        urls[name] = f"cid:{embedded_asset_content_id(name)}"
    return urls


@lru_cache(maxsize=None)
def _read_asset(name: str) -> bytes:
    return (EMAIL_ASSETS_DIR / name).read_bytes()


def embedded_email_assets(html: str) -> list[dict]:
    """Inline image parts for the embedded assets that ``html`` references.

    Each item has the ``name``, ``data``, ``mime_type`` and ``content_id`` keys expected by
    notification-api's SES client for inline images.
    """
    images = []
    for name, mime_type in sorted(EMBEDDABLE_EMAIL_ASSETS.items()):
        content_id = embedded_asset_content_id(name)
        if f"cid:{content_id}" in html:
            images.append({"name": name, "data": _read_asset(name), "mime_type": mime_type, "content_id": content_id})
    return images
