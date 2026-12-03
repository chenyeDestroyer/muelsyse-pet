/* Only this local schema is loaded. No remote validator or persisted credentials. */
window.ui = SwaggerUIBundle({
  url: '/api/openapi.json',
  dom_id: '#swagger-ui',
  deepLinking: true,
  layout: 'BaseLayout',
  defaultModelsExpandDepth: 0,
  validatorUrl: null,
  queryConfigEnabled: false,
  persistAuthorization: false,
  requestInterceptor(request) {
    const target = new URL(request.url, window.location.href);
    request.credentials = 'same-origin';
    if (target.origin === window.location.origin) {
      request.headers = request.headers || {};
      request.headers['X-Pet-Request'] = '1';
    }
    return request;
  }
});
