async (initialPage) => {
  const origin = 'https://127.0.0.1:8080';
  const modulePath = /^\/ui\/_app\/immutable\/entry\/(start|app)\.[A-Za-z0-9_-]+\.js$/;
  const firstRun = { role: 'heading', name: 'Welcome to GARM', path: '/ui/init' };
  const login = { role: 'heading', name: 'Sign in to GARM', path: '/ui/login' };
  const check = (condition, name) => {
    if (!condition) throw new Error(name);
  };
  const browser = initialPage.context().browser();
  check(browser, 'isolated Chromium context unavailable');

  async function observe(blockStart) {
    const userAgent = blockStart ? '__GARM_WITNESS__-fault' : '__GARM_WITNESS__-normal';
    const context = await browser.newContext({ userAgent, ignoreHTTPSErrors: true, serviceWorkers: 'block' });
    try {
      const page = await context.newPage();
      const requests = [];
      const failed = [];
      const responses = [];
      const localPath = (request) => new URL(request.url()).pathname;
      page.on('request', request => requests.push({ path: localPath(request), method: request.method(), origin: new URL(request.url()).origin }));
      page.on('requestfailed', request => failed.push(localPath(request)));
      page.on('response', response => responses.push(response));
      await page.route('**/*', route => {
        const request = route.request();
        const url = new URL(request.url());
        if (url.origin !== origin || request.method() !== 'GET') return route.abort('blockedbyclient');
        if (blockStart && modulePath.test(url.pathname) && url.pathname.includes('/start.')) return route.abort('failed');
        return route.continue();
      });
      const shell = await page.goto(`${origin}/ui/`, { waitUntil: 'networkidle', timeout: 12000 });
      check(shell?.status() === 200 && (await shell.headerValue('content-type'))?.startsWith('text/html'), 'HTML shell did not arrive');
      const form = async (target) => page.getByRole(target.role, { name: target.name, exact: true }).isVisible();
      check(requests.every(request => request.origin === origin && request.method === 'GET'), 'foreign or mutating browser request');
      const moduleResponses = [];
      for (const response of responses.filter(item => modulePath.test(localPath(item.request())))) {
        const path = localPath(response.request());
        const mime = (await response.headerValue('content-type'))?.split(';')[0];
        moduleResponses.push({ path, status: response.status(), mime });
      }
      if (blockStart) {
        check(failed.some(path => modulePath.test(path) && path.includes('/start.')), 'failed-start request was not observed');
        check(!await form(firstRun) && !await form(login), 'semantic form appeared despite failed start module');
        check(!requests.some(request => request.path === '/api/v1/login'), 'bootstrap API ran despite failed start module');
        return { user_agent: userAgent, shell_status: 200, failed_start_observed: true, semantic_form_visible: false };
      }

      await page.getByRole('heading', { name: /^(Welcome to GARM|Sign in to GARM)$/ }).waitFor({ state: 'visible', timeout: 7000 });
      const path = new URL(page.url()).pathname;
      const rendered = path === firstRun.path && await form(firstRun) ? 'FIRST_RUN' :
        path === login.path && await form(login) ? 'SIGN_IN' : 'UNEXPECTED';
      check(rendered !== 'UNEXPECTED', 'an expected semantic heading and route did not agree');
      check(moduleResponses.length === 2 && moduleResponses.every(item => item.status === 200 && item.mime === 'application/javascript'),
        'normal bootstrap modules did not return direct JavaScript');
      check(new Set(moduleResponses.map(item => item.path.match(modulePath)[1])).size === 2, 'start and app observations were not distinct');
      check(!failed.some(path => path.startsWith('/ui/_app/')), 'normal bootstrap resource failed');
      const uiResponses = responses.filter(item => localPath(item.request()) === '/api/v1/login' && item.request().method() === 'GET');
      check(uiResponses.length === 1, 'browser initialization request was absent or duplicated');
      const uiStatus = uiResponses[0].status();
      const readback = await context.request.get(`${origin}/api/v1/controller`, { maxRedirects: 0, timeout: 4000 });
      check(readback.status() === 409 && readback.headers()['content-type']?.includes('application/json'), 'backend did not report fresh initialization guard');
      check((await readback.json()).error === 'init_required', 'backend initialization guard did not match');
      check(requests.every(request => request.origin === origin && request.method === 'GET'), 'foreign or mutating browser request');
      return { user_agent: userAgent, shell_status: 200, rendered, path,
        initialization_route_status: uiStatus, backend_init_required: true, backend_status: 409, modules: moduleResponses };
    } finally {
      await context.close();
    }
  }

  const normal = await observe(false);
  const failed = await observe(true);
  return { schema: 'foundry.garm-rendered-webui.v1', chromium: browser.version(), normal, failed,
    authentication: 'AUTH_NOT_TESTED',
    classification: normal.rendered === 'FIRST_RUN' && normal.initialization_route_status === 409 ?
      'RENDERED_FIRST_RUN_OBSERVED' : 'RENDERED_INITIALIZATION_STATE_MISMATCH' };
}
