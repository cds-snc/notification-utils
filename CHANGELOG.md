# Changelog

## 54.5.0 - 2026-12-04

- Added the `fip` email branding type. `HTMLEmailTemplate` and `EmailPreviewTemplate` accept `branding_type`. When `branding_type == "fip"`, the brand logo (a generated PNG on a 1680px wide artboard, 3× the email content width) is shown 560px wide with `height: auto`, scaling down on narrow screens, with no brand colour border or background, instead of the custom logo layouts.

## 54.4.0 - 2026-12-09

- Added `notifications_utils.data_rates_notice`, moved from notification-admin so the API can share it. It provides the SMS data rates notices, `contains_link`, `split_data_rates_notice` and `add_data_rates_notice`.

## 54.3.3 - 2026-12-08

- Improved safe HTTPS DNS-resolution errors with the failing hostname and port in structured details and redacted exception output.
- Added safe HTTPS error-context formatting while continuing to exclude raw URLs and underlying resolver messages.

## 54.3.2 - 2026-12-04

- Bumped the library version to 54.3.2 and updated the Waffles action to use the matching package version.
- Completed the safe HTTPS refactoring behind a stable public import boundary, with focused address, policy, resolver, connector, error, and client modules.
- Expanded the safe HTTPS and SSRF documentation, including the purpose and limitations of address and network validation.

## 54.3.1 - 2026-12-04

- Improved safe HTTPS connection handling by validating DNS results and connecting to validated numeric addresses while preserving hostname-based TLS verification.
- Added structured request-target, address-policy, redirect, DNS, connection, TLS, and HTTP transport boundaries and errors.
- Added comprehensive tests for safe HTTPS policy enforcement, DNS rebinding protection, redirects, proxy handling, TLS, and response limits.

## 54.3.0 - 2026-10-22

- Added framework-neutral HTTPS URL parsing and global-address policy enforcement.
- Added DNS-pinned HTTPS transport with fresh A/AAAA resolution, numeric-IP connections, hostname-preserving TLS, disabled redirects, and ignored proxy environment variables.
- Added structured policy and transport errors with stable identifiers and retryability fields.
- Rejected deprecated site-local IPv6 addresses (`fec0::/10`) as non-global; Python's `ipaddress` module reports them as global.
- Validated request headers strictly: names must be HTTP tokens and values must be ASCII without control characters (horizontal tab allowed). Malformed headers now fail with `invalid_header` before any network activity instead of leaking raw `ValueError`/`UnicodeEncodeError` from `http.client`.
- Bounded response bodies with a 1 MiB default that callers can change per request with `max_response_bytes`; larger responses raise the non-retryable `response_too_large` error.
- Added deterministic resolver, connector, TLS, redirect, proxy, DNS-rebinding, special-address, and secret-leakage tests.
- Added the safe HTTPS consumer contract in `docs/safe-https.md`.
- Added no new dependency; the implementation uses the standard library and the existing `certifi` dependency.

## 54.2.1 - 2026-12-01

- Maintenance updates and bug fixes.

## 54.2.0 - 2026-11-30

- Enhance email templates with flexible header and footer options
- Add escape_backticks function to handle backticks in templates

## 54.1.1 - 2026-11-19

- Simplify backtick handling in tests and remove redundant cases
- Preserve quoted HTML attributes when escaping backticks
- Escape_backticks should not modify HTML tags or attributes
- Add escape_backticks function to handle backticks in templates
- Additional maintenance and dependency updates.

## 54.1.0 - 2026-11-17

- Remove FF_USE_BILLABLE_UNITS feature flag

## 54.0.0 - 2026-11-12

- Update flask
- Serve gallery locally on build
- Correct Backstage catalog metadata
- Correct Backstage library classification and ownership
- Add a script to generate html for a number of sample emails

## 53.3.0 - 2026-11-03

- Version email branding images in the repo and serve them per environment
- Remove Emudrha workaround
- Emudrha workaround

## 53.2.37 - 2026-10-26

- Strip language and RTL tags from plain-text emails

## 53.2.36 - 2026-10-26

- Strip emphasis markdown from email preheader
- Distrust emSign ECC Root CA - G3 and Comodo AAA roots

## 53.2.35 - 2026-10-21

- Update python certifi
- Security: add zizmor check for unpinned GitHub Actions
- Security: pin GitHub Actions to SHA
- Additional maintenance and dependency updates.

## 53.2.34 - 2026-08-12

- Better parallel_process_iterable thread safety

## 53.2.33 - 2026-07-30

- Update all minor dependencies

## 53.2.32 - 2026-07-23

- Updated redis calls to set bounce rate emails

## 53.2.31 - 2026-07-23

- Update alt text for government logos in email templates

## 53.2.30 - 2026-07-21

- Fix/mistune concurrency issues

## 53.2.29 - 2026-07-09

- Add allowed url characters to a safelist
- Update all patch dependencies

## 53.2.28 - 2026-07-07

- Update all patch dependencies
- Additional maintenance and dependency updates.

## 53.2.27 - 2026-07-07

- Update dependency werkzeug to v3.1.6 [security]

## 53.2.26 - 2026-06-25

- Detect duplicate recipients in CSV uploads (#3319)
- Escape href/title attrs and restrict URL schemes in email markdown links
- Additional maintenance and dependency updates.

## 53.2.24 - 2026-06-02

- Raise an error when users try to send to unsupported countries

## 53.2.23 - 2026-04-22

- Update dependency cryptography to v46 [security]

## 53.2.22 - 2026-04-14

- Added additional sms frag counting test cases

## 53.2.21 - 2026-04-08

- Normalize newlines before doing the character count for sms
- Commit Dockerfile devcontainer fixes
- Additional maintenance and dependency updates.

## 53.2.20 - 2026-03-18

- Update all minor dependencies
- Add a script to output a csv file with the international rates
- Additional maintenance and dependency updates.

## 53.2.19 - 2026-03-11

- Fix sms variable counting bug

## 53.2.18 - 2026-03-11

- Fix another SMS fragment counter bug, add some reusable tests
- Fix bug with `get_sms_fragment_count`

## 53.2.16 - 2026-03-09

- Feat/update rates table
- Additional maintenance and dependency updates.

## 53.2.15 - 2026-02-11

- Fix multi-line conditional parsing in HTML email template previews
- Additional maintenance and dependency updates.

## 53.2.14 - 2026-02-10

- Add support to use billable units in the daily/annual limits
- Task/removeoldkeys
- Fix formatting of long links in emails
- Additional maintenance and dependency updates.

## 53.2.12 - 2025-12-04

- Update version to 53.2.12 and dependencies in requirements.txt
- Fix failing tests
- Apply suggestion from @andrewleith
- Update tests
- Update LINK_STYLE to ensure proper word breaking for long links

## 53.2.11 - 2025-11-25

- Bump utils to 53.2.11
- Update all patch dependencies

## 53.2.10 - 2025-11-18

- Set a min default of worker count to 1
- Additional maintenance and dependency updates.

## 53.2.9 - 2025-11-05

- Allow international sms sending via bulk api endpoint
- Additional maintenance and dependency updates.

## 53.2.8 - 2025-09-16

- Update dependency werkzeug to v3.0.6 [security]

## 53.2.7 - 2025-09-15

- Update dependency setuptools to v78 [security]

## 53.2.6 - 2025-09-03

- Fix nested list padding

## 53.2.5 - 2025-08-29

- Fix padding for nested lists
- Task/remove seed
- Revert "feat: add xray trace ids to logs (#368)"
- Additional maintenance and dependency updates.

## 53.2.4 - 2025-06-03

- Add xray trace ids to logs

## 53.2.3 - 2025-05-29

- Add timing information to additional logging details

## 53.2.2 - 2025-05-13

- Debug annual limits
- Update all patch dependencies
- Update dependency jinja2 to v3.1.6 [security]
- Update all non-major github action dependencies

## 53.2.1 - 2025-05-12

- Set seeding_at only after the seeded data exists in Redis
- Dependency updates
- Make poetry venv path static
- Additional maintenance and dependency updates.

## 53.2.0 - 2025-02-18

- Edited redis client
- Restore git blame usefulness
- Additional maintenance and dependency updates.

## 53.1.2 - 2025-01-22

- Task/bulk sms poor csv performance
- Additional maintenance and dependency updates.

## 53.1.1 - 2025-01-20

- Bump waffles version
- Make recipient placeholders in templates look like placeholders

## 53.1.0 - 2025-01-09

- Task/pre 3.12 recipient csv annual limit validation merge in to main

## 53.0.4 - 2025-01-08

- Fix the preview formatting when a variable appears in a link url

## 53.0.3 - 2025-01-07

- Fix/seeding
- Ensure Ruff checks formatting during CI checks

## 53.0.2 - 2024-12-11

- Feat/rtl 2

## 53.0.1 - 2024-12-02

- Add setuptools to waffles requirements.txt

## 53.0.0 - 2024-12-02

- Upgrade to python 3.12

## 52.4.0 - 2024-11-21

- Fix bug in delete_hash_fields

## 52.3.9 - 2024-11-14

- Unify all gets to return None if no values present in Redis

## 52.3.8 - 2024-11-13

- Fix seeding bugs add missing tests

## 52.3.7 - 2024-11-12

- Annual Limit daily delivered & failed notification counts and seeding implementation

## 52.3.6 - 2024-10-30

- Add Redis client for annual limits
- Additional maintenance and dependency updates.

## 52.3.5 - 2024-10-16

- Task/fix template typo

## 52.3.4 - 2024-10-16

- Feat/add rtl support
- Update github/codeql-action action to v2.26.6
- Additional maintenance and dependency updates.

## 52.3.3 - 2024-09-10

- Bump patch deps

## 52.3.2 - 2024-09-10

- Bump minor deps

## 52.3.1 - 2024-09-10

- Bump waffles version

## 52.3.0 - 2024-09-10

- Update dependency certifi to v2024 [security]
- Update dependency cryptography to v43 [security]

## 52.2.9 - 2024-08-29

- Feat/add cache keys
- Additional maintenance and dependency updates.

## 52.2.8 - 2024-08-12

- Update all patch dependencies
- Add formatter pre-commit hook
- Migrate to the Ruff formatter
- Additional maintenance and dependency updates.

## 52.2.7 - 2024-06-18

- Update all minor dependencies

## 52.2.6 - 2024-06-18

- Update dependency werkzeug to v3 [security]
- Task/remove system status + release 52.2.5
- Update github/codeql-action action to v2.25.6
- Additional maintenance and dependency updates.

## 52.2.4 - 2024-05-21

- Reinstate bulk sms limit

## 52.2.3 - 2024-05-15

- Update all patch dependencies
- Update github/codeql-action action to v2.25.3

## 52.2.2 - 2024-05-01

- Update all patch dependencies

## 52.2.1 - 2024-04-29

- Update github/codeql-action action to v2.25.1
- Feat/add support for custom alt text

## 52.2.0 - 2024-04-26

- Revert PR #278 which added additional length checks to bulk SMS sends
- Revert "Exclude content length errors from recipient_error prop (#290)"

## 52.1.10 - 2024-04-24

- Exclude content length errors from recipient_error prop

## 52.1.9 - 2024-04-23

- Bump utils and waffles reference to utils

## 52.1.8 - 2024-04-22

- Announce placeholders
- Fix email template title
- Additional maintenance and dependency updates.

## 52.1.6 - 2024-03-11

- Validate variables in CSV do not exceed daily limit
- Update github/codeql-action action to v2.24.6
- Update github/codeql-action action to v2.24.5

## 52.1.5 - 2024-03-05

- Fix validation bug when phone number in None

## 52.1.4 - 2024-03-05

- Update all minor dependencies
- Added PR template
- Additional maintenance and dependency updates.

## 52.1.3 - 2024-02-22

- Upgrade poetry and cryptography

## 52.1.2 - 2024-02-14

- Add decrby to redis_client
- Remove custom IRCC seals tags as a feature

## 52.1.0 - 2024-02-01

- Add Inuktitut to GCNotify
- Update github/codeql-action action to v2.23.1
- Additional maintenance and dependency updates.

## 52.0.19 - 2024-01-30

- Update all patch dependencies

## 52.0.18 - 2024-01-16

- Update boto try
- Fix/system status add logging
- Update github/codeql-action action to v2.23.0
- Additional maintenance and dependency updates.

## 52.0.17 - 2023-12-20

- Feat/add system status utilities

## 52.0.16 - 2023-11-29

- Revert boto3 and awscli dep bumps

## 52.0.15 - 2023-11-28

- Replace a signed secret in the api log message

## 52.0.14 - 2023-11-23

- Update RecipientCSV to count SMS by message instead of by parts
- Security/pin cryptography 41.0.2
- Pin certifi to 2023.7.22

## 52.0.13 - 2023-11-20

- Update all patch dependencies
- Pin dependencies
- Update all non-major github action dependencies
- Add catalog-info.yaml
- Created local '.github/workflows/backstage-catalog-helper.yml' from remote 'tools/sre_file_sync/backstage-catalog-helper.yml'
- Additional maintenance and dependency updates.

## 52.0.12 - 2023-10-05

- Fix assumption of required header being the first column

## 52.0.11 - 2023-10-03

- Maintenance updates and bug fixes.

## 52.0.10 - 2023-10-03

- Update waffles
- Updated recipients.csv to accept both lang
- Add the python extension to the dev container
- Remove some mypy ignore statements that are no longer needed
- Additional maintenance and dependency updates.

## 52.0.9 - 2023-09-12

- Update dependency pyyaml to v5.4 [security]

## 52.0.8 - 2023-09-11

- Ensure french characters do not get downgraded when sanitizing text
- Bump waffles version

## 52.0.7 - 2023-09-08

- Update all patch dependencies

## 52.0.6 - 2023-08-17

- Update all patch dependencies
- Additional maintenance and dependency updates.

## 52.0.5 - 2023-08-17

- Update github/codeql-action action to v2.21.3
- Add char limit for template names
- Update all minor dependencies
- Additional maintenance and dependency updates.

## 52.0.4 - 2023-07-19

- New cache keys for email daily limit
- Bump the Flask version for waffles
- Additional maintenance and dependency updates.

## 52.0.3 - 2023-07-17

- Bump the Flask version for waffles
- Additional maintenance and dependency updates.

## 52.0.2 - 2023-07-17

- Add email daily count cache key
- Additional maintenance and dependency updates.

## 52.0.1 - 2023-07-17

- Downgrade PyYaml from 5.4.1 -> 5.3.1
- Update all non-major github action dependencies

## 52.0.0 - 2023-07-11

- Upgrade flask and werkzeug
- Update all non-major docker images
- Update dependency bleach to v6
- Update dependency mypy to v1
- Update dependency black to v23
- Lock file maintenance
- Additional maintenance and dependency updates.

## 51.0.4 - 2023-06-19

- Maintenance updates and bug fixes.

## 51.0.3 - 2023-06-19

- Update all patch dependencies

## 51.0.2 - 2023-06-19

- Add an email character limit

## 51.0.1 - 2023-06-12

- Update all patch dependencies

## 51.0.0 - 2023-06-05

- Change token code to not have a salt argument
- A11y/add scope to preview template html

## 50.3.4 - 2023-05-19

- Add `get_total_hard_bounces` to the bounce rate client
- Update all non-major github action dependencies
- Improve typing and documentation

## 50.3.3 - 2023-05-10

- Tweak token code

## 50.3.2 - 2023-05-04

- Switch from ms to seconds, add a fn for debugging for debugging
- Add `notification_id` as an arg to `set_sliding_notifications` and `set_sliding_hard_bounce`
- Use utcnow() instead of now(), remove rounding
- Use ZCOUNT
- Improve the tests for `get_bounce_rate`

## 50.3.1 - 2023-05-01

- New release 50..3.1
- Update waffles to use latest utils version

## 50.3.0 - 2023-04-26

- Fix numeric characters transforming into ordered list following a bullet list item

## 50.2.5 - 2023-04-26

- Add a minimum volume check when returning a service's bounce rate
- Update waffes to use latest utils

## 50.2.4 - 2023-04-25

- Add seeding complete flag

## 50.2.3 - 2023-04-24

- Fix some sorted set bugs, add more realistic Redis testing
- Change how seeded data works

## 50.2.2 - 2023-04-17

- Lock file maintenance

## 50.2.1 - 2023-04-17

- Update all patch dependencies
- Update all non-major docker images
- Update all non-major github action dependencies

## 50.2.0 - 2023-04-13

- Add redis key for seeded data
- Additional maintenance and dependency updates.

## 50.1.10 - 2023-03-27

- Log last 2 characters of sensitive values

## 50.1.9 - 2023-03-21

- Make salt optional for tokens

## 50.1.8 - 2023-03-15

- Update notification utils to 50.1.8
- Update all non-major github action dependencies
- Pin dependencies
- Update all patch dependencies
- Update all minor dependencies

## 50.1.7 - 2023-03-14

- Need a new patch version
- Updating waffles for new version of utils 50.1.6

## 50.1.6 - 2023-03-09

- Fix version
- Add functions for bounce rates

## 50.1.5 - 2023-03-07

- Task/add fns for sorted sets
- Additional maintenance and dependency updates.

## 50.1.4 - 2023-03-02

- Maintenance updates and bug fixes.

## 50.1.3 - 2023-03-02

- Initial migration to Poetry

## 50.1.2 - 2023-01-30

- Fix/enhanced logging
- Add CodeQL workflow for GitHub code scanning
- Fix bug where custom branding is not showing up in Outlook
- Additional maintenance and dependency updates.

## 50.1.1 - 2023-01-19

- Feat/improve logging
- Split up the email template into smaller chunks
- Remove generate SBOM action

## 50.1.0 - 2022-12-13

- Update all minor dependencies

## 50.0.1 - 2022-12-13

- Switch waffles to ubuntu base image

## 50.0.0 - 2022-11-29

- Upgrade to Python 3.10
- Update cds-snc/security-tools digest to 00801dc
- Redirect to GH wiki instead of Google doc
- Added doc on how to allow an URL to WAF rules
- Update dependency phonenumbers to v8.12.57
- Update mcr.microsoft.com/vscode/devcontainers/python:0-3.9 docker digest to 30cd5aa
- Additional maintenance and dependency updates.

## 49.1.0 - 2022-10-25

- Fix/lang tags
- Update actions/checkout digest to e2f20e6
- Update all patch dependencies
- Update mcr.microsoft.com/vscode/devcontainers/python:0-3.9 docker digest to 9fef24b
- Additional maintenance and dependency updates.

## 49.0.0 - 2022-10-06

- Use number of message parts in RecipientCSV validation
- Pin dependencies
- Add renovate.json
- Waffles needs updated utils for api

## 48.3.0 - 2022-09-20

- Add sms count to redis
- Remove path:path from waffles
- Print Waffles failures
- Fix is_conditional bug

## 48.2.0 - 2022-09-12

- Fix/repeated lang tags

## 48.1.1 - 2022-09-08

- Add support for GCA extra routes in waffles
- Placeholder meta

## 48.1.0 - 2022-08-29

- Version number
- Placeholder meta
- Update README.md
- Support base64_uuid in urls

## 48.0.0 - 2022-07-11

- Bump flask to v2

## 47.0.0 - 2022-07-06

- Pin werkzeug to 2.0.2
- Update dependencies (part of werkzeug upgrade)
- Generate Software Bill of Materials
- GitHub waffles action by pinning markupsafe

## 46.5.0 - 2022-04-04

- Created local '.github/workflows/s3-backup.yml' from remote 'tools/sre_file_sync/s3-backup.yml'
- Get class attribute name/values
- Change master to main in workflows
- Fixed location of the waffle python script in docker entry point
- Latest round for the waffle github action
- Check and hit if Flask endpoints are reachable by WAF

## 46.4.0 - 2021-11-03

- Fixed typesafety errors and installed type stubs
- Fixed typo
- Added stub types for pytz and freezegun
- Fixed import
- Let's try these deps
- Supress type hints on dynamic statsd member of current_app
- Additional maintenance and dependency updates.

## 46.3.0 - 2021-09-21

- Update version given change in placeholde regex
- Fix template brackets bug

## 46.2.0 - 2021-08-27

- Strip html from preheader for templates where html is allowed

## 46.1.0 - 2021-08-27

- Add 2 more IRCC seals
- Upgrade test env to python 3.9

## 46.0.0 - 2021-08-25

- Add an argument to allow arbitrary html

## 45.0.0 - 2021-08-24

- Started work on custom hardcoded tag for Global Affairs
- Add a (mostly) empty log folder
- Adding mypy check to run_tests.sh since I had forgotten to do that

## 44.1.0 - 2021-07-27

- Forgot to update version of the package
- Adding ability to get all keys matching a specific pattern. Added functions to construct the service and template keys
- MyPy "check untyped definitions"

## 44.0.0 - 2021-07-20

- Add a custom parser to insert the divs with lang attributes
- Added alt text to the Canada Wordmark
- Adding MyPy to CI
- Fix black config
- Additional maintenance and dependency updates.

## 43.11.1 - 2021-06-04

- Fix height of FR GoC logo

## 43.11.0 - 2021-05-31

- Dark mode support for emails

## 43.10.0 - 2021-05-26

- Show logos in email previews

## 43.9.1 - 2021-05-17

- Avoid confusion between list and bold

## 43.9.0 - 2021-05-10

- Add bold, italic and h2 header

## 43.8.0 - 2021-05-04

- Bump dependencies

## 43.7.0 - 2021-04-29

- Better list item style for Outlook

## 43.6.0 - 2021-04-20

- Record StatsD stats with and without service IDs

## 43.5.1 - 2021-04-19

- Reverse arguments for timing_with_dates

## 43.5.0 - 2021-04-19

- Add Redis keys when near or over the daily limit

## 43.4.0 - 2021-02-03

- Maintenance updates and bug fixes.
- Additional maintenance and dependency updates.

## 43.3.1 - 2021-01-21

- Add missing typings in strftime
- Added unit-tests for strftime_codes
- Review: Addressed comments and made changes
- Brackets yo
- Update notifications_utils/template.py
- Deleted unused constants
- Additional maintenance and dependency updates.

## 43.3.0 - 2020-12-10

- Update tests/conftest.py
- Update notifications_utils/statsd_decorators.py
- Bumped the version to the next minor release with the addition of statsd_catch
- Improve existing test around statsd
- Doc: Added docstring on the statsd_catch annotation
- Added a statsd_catch annotation to count thrown exceptions

## 43.2.2 - 2020-12-03

- Resolved dependency hell with latest pip resolver upgrade

## 43.2.1 - 2020-12-02

- Bump some dependencies to avoid pip issues

## 43.2.0 - 2020-11-23

- Store email assets on canada.ca

## 43.1.3 - 2020-11-06

- Update preview template styles

## 43.1.2 - 2020-11-03

- Upgrade Python dependencies

## 43.1.1 - 2020-10-22

- Remove queuing for StatsD client

## 43.1.0 - 2020-10-21

- Cache DNS requests for StatsD host

## 43.0.6 - 2020-10-07

- Bump dependencies on 2020-10-07

## 43.0.5 - 2020-10-05

- Bug: hyphens_with_en_dashes cleans up pipes

## 43.0.4 - 2020-09-28

- Support translation of template fields

## 43.0.3 - 2020-09-24

- Whitespace before a pipe is fine

## 43.0.2 - 2020-09-21

- Validate email addresses with special characters

## 43.0.1 - 2020-07-31

- Add french values that convert to "true"

## 43.0.0 - 2020-07-27

- Rename whitelist
- Clean up a bit
- Added SECURITY.md
- Added LICENSE.suggested
- Added CONTRIBUTING.md
- Added .github/stale.yml
- Additional maintenance and dependency updates.

## 42.1.5 - 2020-05-28

- Fix alignment of custom branding logos

## 42.1.4 - 2020-05-27

- More fixes
- Fixed tests
- Allow max rows to be set from the outside

## 42.1.3 - 2020-05-25

- Fix alignment of bottom logo
- Ignore a long string that can't easily be broken
- Center emails on larger screens
- CSS changes for FIP emails
- Update version
- Just format the message as a string, remove fancyness that was not working anyway

## 42.1.1 - 2020-05-15

- Restore old french fip branding for migration purposes

## 42.1.0 - 2020-05-12

- Add / edit some tests
- Change branding check to french_banner_fip check

## 42.0.2 - 2020-05-11

- Moved the colons inside the brackets so we can add a space before the colon for french

## 42.0.1 - 2020-05-08

- Added [] to sms preview template so we can translate it in the admin

## 42.0.0 - 2020-05-06

- Updated major version
- Update version
- Make branding variable names easier to understand

## 41.0.1 - 2020-04-30

- Bump bleach

## 41.0.0 - 2020-04-24

- Update version
- Fix broken mock in tests
- Code style fixes
- Add support for 'local' jinja filepaths to be used from the admin and api repos

## 40.0.3 - 2020-04-16

- Fix test;
- Reduce StatsD error to warning

## 40.0.2 - 2020-04-02

- Version

## 40.0.1 - 2020-04-02

- More jinja
- Jinja
- Update test
- Handle fr fip

## 39.0.2 - 2020-03-06

- Update phone validation
- Phone
- Check for semi colon
- Test

## 39.0.1 - 2020-03-04

- Package bumps

## 39.0.0 - 2020-03-04

- Bumps

## 38.0.1 - 2020-02-20

- Padding

## 38.0.0 - 2020-02-20

- Padding
- Fix image size

## 37.0.0 - 2020-01-10

- Add no branding option

## 36.0.3 - 2019-11-08

- Hopefully fixed tests
- Rerun tests
- Added square brackets, bumped patch version

## 36.0.2 - 2019-10-24

- Bump
- Push down content for branded template

## 36.0.1 - 2019-10-23

- Maintenance updates and bug fixes.

## 36.0.0 - 2019-10-23

- Brand template

## 35.0.6 - 2019-10-23

- Template update

## 35.0.5 - 2019-10-23

- Align left vs centre

## 35.0.4 - 2019-10-23

- Update version.py

## 35.0.3 - 2019-10-23

- CI update
- Move fip

## 35.0.2 - 2019-09-04

- Maintenance updates and bug fixes.

## 35.0.1 - 2019-09-04

- Upstream changes

## 34.0.11 - 2019-08-15

- REP-340: Fix statsd error handling
- Use StringIO to preserve new lines in quoted csvs
- Exclude vscode files
- REP-340: Create a custom statsd client
- REP-340: Use git ref for statsd-client
- REP-340: Use a different statsd client
- Additional maintenance and dependency updates.

## 34.0.10 - 2019-08-07

- Conf timezone

## 34.0.9 - 2019-08-06

- Maintenance updates and bug fixes.

## 34.0.8 - 2019-08-01

- Removed file writing from prod logging

## 34.0.7 - 2019-07-18

- Don't include URLs in the preheader
- Put space between r and slash in <br /> tag
- Strip all whitespace from placeholders in RecipientCSV

## 34.0.6 - 2019-07-12

- International

## 34.0.5 - 2019-07-11

- Removing overt references to GOV.UK Notify
- Swap images to use .png format
- Swap to pngs

## 34.0.4 - 2019-07-11

- Maintenance updates and bug fixes.

## 34.0.3 - 2019-07-10

- Maintenance updates and bug fixes.

## 34.0.2 - 2019-07-10

- More test fixes
- Switch to non-slim
- Switch to bash
- Switch to stretch
- More replacements
- Update main.workflow
- Additional maintenance and dependency updates.

## 34.0.1 - 2019-07-10

- Update timezone
- Update email template

## 33.0.0 - 2019-07-01

- Update pytest from 4.6.3 to 5.0.0
- Letters older than 24 hours cannot be cancelled
- Define letter statuses for which a letter job can be cancelled
- Bump pyyaml to 4.2b1 to fix security warning
- Add alt text of brand to HTMLEmailTemplate
- Rename 'brand_name' to 'brand_text'
- Additional maintenance and dependency updates.
