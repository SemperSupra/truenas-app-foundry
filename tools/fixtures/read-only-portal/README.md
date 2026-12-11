# Public read-only portal smoke fixture

Generic synthetic HTTP/CLI/browser and disposable Compose example for an application portal.
Only invented records, no product source, credentials, personal data or production endpoints.
No authentication mechanism or product security acceptance is implied. The host HTTP fixture
binds loopback, and the container publishes only a loopback port. Standard public GitHub-hosted
Linux jobs run independently. The public Python image tag is only used for acquisition;
the runtime uses the digest resolved and recorded during the test.

The ordinary smoke checks compare a single query result across API and CLI, exercise
empty/invalid queries and rejected POST, and optionally submit the form using an actual browser.
The Compose job additionally exercises two complete teardown/recreate cycles with a retained
synthetic instance marker and observes the effective runtime hardening. It is not a native
TrueNAS Apps F0-F5 qualification, catalog integration, production portal, or private acceptance.
