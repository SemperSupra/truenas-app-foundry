import subprocess
import unittest
from unittest.mock import patch

from tools import validate_garm_controller_app as app


SHELL = '''<!doctype html><script>Promise.all([
    import("./_app/immutable/entry/start.Ab12.js"),
    import('/ui/_app/immutable/entry/app.Cd34.js')
]);</script>'''


def response(body, media_type, status=200, prefix=""):
    headers = f"{prefix}  HTTP/1.1 {status}\n  Content-Type: {media_type}\n"
    return subprocess.CompletedProcess([], 0, stdout=body, stderr=headers)


class WebUIBootstrapTests(unittest.TestCase):
    def test_reads_both_exact_local_module_references(self):
        with patch.object(app, "run", side_effect=[
            response(SHELL, "text/html; charset=utf-8"),
            response("export const start = () => {};", "application/javascript"),
            response("export const app = {};", "application/javascript"),
        ]) as run:
            app.require_webui_bootstrap("fixture")
        self.assertEqual([call.args[0][-2] for call in run.call_args_list], [
            "https://127.0.0.1:8080/ui/",
            "https://127.0.0.1:8080/ui/_app/immutable/entry/start.Ab12.js",
            "https://127.0.0.1:8080/ui/_app/immutable/entry/app.Cd34.js",
        ])

    def test_rejects_liveness_only_placeholder(self):
        with patch.object(app, "run", return_value=response("<html>ok</html>", "text/html")):
            with self.assertRaisesRegex(app.ValidationError, "one local start"):
                app.require_webui_bootstrap("fixture")

    def test_rejects_external_module_without_fetching_it(self):
        external = SHELL.replace("./_app", "https://example.invalid/_app")
        with patch.object(app, "run", return_value=response(external, "text/html")) as run:
            with self.assertRaisesRegex(app.ValidationError, "one local start"):
                app.require_webui_bootstrap("fixture")
        self.assertEqual(run.call_count, 1)

    def test_rejects_bare_module_specifier_without_fetching_it(self):
        bare = SHELL.replace("./_app", "_app")
        with patch.object(app, "run", return_value=response(bare, "text/html")) as run:
            with self.assertRaisesRegex(app.ValidationError, "one local start"):
                app.require_webui_bootstrap("fixture")
        self.assertEqual(run.call_count, 1)

    def test_rejects_html_fallback_for_module_despite_200(self):
        with patch.object(app, "run", side_effect=[
            response(SHELL, "text/html"), response(SHELL, "text/html; charset=utf-8"),
        ]):
            with self.assertRaisesRegex(app.ValidationError, "application/javascript"):
                app.require_webui_bootstrap("fixture")

    def test_rejects_html_even_if_mislabeled_as_javascript(self):
        with patch.object(app, "run", side_effect=[
            response(SHELL, "text/html"), response(SHELL, "application/javascript"),
        ]):
            with self.assertRaisesRegex(app.ValidationError, "returned HTML"):
                app.require_webui_bootstrap("fixture")

    def test_rejects_redirect_followed_by_success(self):
        redirected = response("export {};", "application/javascript", prefix="  HTTP/1.1 302 Found\n")
        with patch.object(app, "run", return_value=redirected):
            with self.assertRaisesRegex(app.ValidationError, "one successful direct response"):
                app.webui_get("fixture", "/ui/", "application/javascript")

    def test_rejects_empty_or_out_of_bounds_body(self):
        for body in ("", "x" * (app.WEBUI_MAX_BYTES + 1)):
            with self.subTest(length=len(body)):
                with patch.object(app, "run", return_value=response(body, "text/html")):
                    with self.assertRaisesRegex(app.ValidationError, "empty or out of bounds"):
                        app.webui_get("fixture", "/ui/", "text/html")
