"""Local API documentation contracts; temporary runtime, no model or remote calls."""

from html.parser import HTMLParser
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from fastapi.testclient import TestClient

from web_server import WebService


ROOT = Path(__file__).resolve().parents[2]
VENDOR = ROOT / 'web' / 'vendor' / 'swagger-ui'


class DocumentResources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.resources = []
        self.inline = []

    def handle_starttag(self, tag, attributes):
        values = dict(attributes)
        if tag == 'script':
            if 'src' not in values:
                self.inline.append(tag)
            else:
                self.resources.append(values['src'])
        if tag == 'link' and 'href' in values:
            self.resources.append(values['href'])
        if tag == 'style' or 'style' in values or any(key.startswith('on') for key in values):
            self.inline.append(tag)


class FastAPIDocsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory(prefix='fastapi-docs-')
        self.root = Path(self.temporary.name)
        runtime = SimpleNamespace(_settings=lambda: SimpleNamespace(project_dir=self.root))
        self.service = WebService(runtime)
        self._client = None

    def tearDown(self):
        if self._client is not None:
            self._client.close()
        self.service.stop()
        self.temporary.cleanup()

    @property
    def client(self):
        self.assertTrue(hasattr(self.service, 'app'), 'Docs require the real FastAPI application')
        if self._client is None:
            self._client = TestClient(self.service.app, base_url=self.service.url,
                                      client=('127.0.0.1', 50000), raise_server_exceptions=False)
        return self._client

    def authenticate(self):
        self.assertEqual(self.client.get('/').status_code, 200)

    def test_docs_and_assets_require_existing_homepage_cookie(self):
        for path in ('/docs', '/api/openapi.json', '/api/docs-assets/docs-init.js'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn('set-cookie', response.headers)
        self.authenticate()
        self.assertEqual(self.client.get('/docs').status_code, 200)

    def test_docs_page_has_only_local_external_resources_and_no_token(self):
        self.authenticate()
        response = self.client.get('/docs')
        self.assertEqual(response.status_code, 200)
        self.assertIn('text/html', response.headers['content-type'])
        self.assertIn("script-src 'self'", response.headers['content-security-policy'])
        self.assertIn("style-src 'self'", response.headers['content-security-policy'])
        parsed = DocumentResources()
        parsed.feed(response.text)
        self.assertEqual(parsed.inline, [])
        self.assertEqual(set(parsed.resources), {
            '/api/docs-assets/swagger-ui.css', '/api/docs-assets/swagger-ui-bundle.js',
            '/api/docs-assets/docs-init.js',
        })
        self.assertNotIn(self.service._cookie, response.text)
        self.assertIn('当前数据', response.text)
        self.assertIn('离线练习实例', response.text)
        self.assertNotIn('/docs', self.client.get('/api/openapi.json').json()['paths'])

    def test_vendor_assets_are_local_and_fixed_allowlist_is_enforced(self):
        self.authenticate()
        for name, media_type in (('swagger-ui-bundle.js', 'javascript'),
                                 ('swagger-ui.css', 'text/css'), ('docs-init.js', 'javascript')):
            with self.subTest(name=name):
                response = self.client.get('/api/docs-assets/' + name)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, (VENDOR / name).read_bytes())
                self.assertIn(media_type, response.headers['content-type'])
                self.assertEqual(response.headers['x-content-type-options'], 'nosniff')
        for name in ('LICENSE', 'README.md', 'missing.js', '%2e%2e%2fapp.js', '%2e%2e%5capp.js'):
            with self.subTest(name=name):
                self.assertEqual(self.client.get('/api/docs-assets/' + name).status_code, 404)

    @unittest.skipUnless(shutil.which('node'), 'Node.js verifies the real browser initializer')
    def test_initializer_uses_local_schema_and_marks_only_same_origin_requests(self):
        self.assertTrue((VENDOR / 'docs-init.js').is_file(), 'Local Swagger initializer is missing')
        script = r'''
const fs = require('fs');
const vm = require('vm');
let configuration;
const window = {location: {href: 'http://127.0.0.1:8765/docs', origin: 'http://127.0.0.1:8765'}};
const context = {window, URL, SwaggerUIBundle: options => {configuration = options; return {};}};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), context);
const same = configuration.requestInterceptor({url: '/api/chat', headers: {Existing: 'yes'}});
const absolute = configuration.requestInterceptor({url: 'http://127.0.0.1:8765/api/openapi.json'});
const remote = configuration.requestInterceptor({url: 'https://other.example/api/chat', headers: {}});
process.stdout.write(JSON.stringify({
    url: configuration.url, validatorUrl: configuration.validatorUrl,
    queryConfigEnabled: configuration.queryConfigEnabled,
    persistAuthorization: configuration.persistAuthorization,
    same, absolute, remote
}));
'''
        process = subprocess.run(['node', '-e', script, str(VENDOR / 'docs-init.js')],
                                 capture_output=True, text=True, check=True)
        result = json.loads(process.stdout)
        self.assertEqual(result['url'], '/api/openapi.json')
        self.assertIsNone(result['validatorUrl'])
        self.assertFalse(result['queryConfigEnabled'])
        self.assertFalse(result['persistAuthorization'])
        self.assertEqual(result['same']['headers'], {'Existing': 'yes', 'X-Pet-Request': '1'})
        self.assertEqual(result['same']['credentials'], 'same-origin')
        self.assertEqual(result['absolute']['headers']['X-Pet-Request'], '1')
        self.assertNotIn('X-Pet-Request', result['remote']['headers'])


if __name__ == '__main__':
    unittest.main()
