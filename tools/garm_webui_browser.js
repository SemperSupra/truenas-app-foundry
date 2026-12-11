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

  async function observeAuthenticated() {
    const userAgent = '__GARM_WITNESS__-auth';
    const context = await browser.newContext({ userAgent, ignoreHTTPSErrors: true, serviceWorkers: 'block' });
    const receipt = { user_agent: userAgent, result: 'AUTHENTICATED_READ_ONLY_NOT_OBSERVED', phase: 'first-run' };
    try {
      const username = 'foundry-' + crypto.randomUUID().slice(0, 8);
      const password = 'Fixture!' + crypto.randomUUID();
      const provision = await context.request.post(`${origin}/api/v1/first-run`, {
        data: { username, password, full_name: 'Disposable Foundry fixture', email: 'garm-fixture@example.invalid' },
        maxRedirects: 0, timeout: 5000,
      });
      receipt.first_run_status = provision.status();
      check(receipt.first_run_status === 200, 'product first-run prefix failed');

      receipt.phase = 'unauthenticated-read';
      const denied = await context.request.get(`${origin}/api/v1/controller?foundry_observation=before-login`,
        { maxRedirects: 0, timeout: 5000 });
      receipt.unauthenticated_read_status = denied.status();
      check(receipt.unauthenticated_read_status === 401, 'protected controller read was not denied before login');

      receipt.phase = 'browser-login';
      const page = await context.newPage();
      let loginWindow = false;
      let loginAttempts = 0;
      let blockedAttempts = 0;
      await page.routeWebSocket('**/*', socket => socket.close({ code: 1008, reason: 'outside the fixed read-only witness' }));
      await page.route('**/*', async route => {
        const request = route.request();
        const url = new URL(request.url());
        if (url.origin === origin && request.method() === 'GET') return route.continue();
        if (loginWindow && loginAttempts === 0 && url.origin === origin &&
            request.method() === 'POST' && url.pathname === '/api/v1/auth/login' && !url.search) {
          loginAttempts += 1;
          const response = await route.fetch({ maxRedirects: 0, timeout: 6000 });
          if (response.status() >= 300 && response.status() < 400) return route.abort('blockedbyclient');
          return route.fulfill({ response });
        }
        blockedAttempts += 1;
        return route.abort('blockedbyclient');
      });
      await page.goto(`${origin}/ui/login`, { waitUntil: 'domcontentloaded', timeout: 12000 });
      await page.getByRole('heading', { name: 'Sign in to GARM', exact: true }).waitFor({ timeout: 7000 });
      await page.getByLabel('Username', { exact: true }).fill(username);
      await page.getByLabel('Password', { exact: true }).fill(password);
      loginWindow = true;
      const [loginResponse] = await Promise.all([
        page.waitForResponse(item => item.url() === `${origin}/api/v1/auth/login` && item.request().method() === 'POST', { timeout: 7000 }),
        page.getByRole('button', { name: 'Sign in', exact: true }).click({ timeout: 7000 }),
      ]);
      loginWindow = false;
      receipt.browser_login_status = loginResponse.status();
      receipt.browser_login_posts = loginAttempts;
      check(receipt.browser_login_status === 200 && loginAttempts === 1, 'one browser login did not succeed');
      await page.getByRole('heading', { name: 'Dashboard', exact: true }).waitFor({ timeout: 7000 });
      check(new URL(page.url()).pathname === '/ui/', 'authenticated dashboard route differed');
      receipt.dashboard_rendered = true;

      receipt.phase = 'authenticated-read';
      const readback = await page.evaluate(async () => {
        const response = await fetch('/api/v1/controller?foundry_observation=after-login', {
          credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(5000),
        });
        const media = response.headers.get('content-type')?.split(';')[0];
        if (response.status !== 200 || media !== 'application/json') return { status: response.status, media };
        const data = await response.json();
        const id = data.controller_id;
        if (typeof id !== 'string' || !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(id)) {
          return { status: response.status, media };
        }
        const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(id));
        return { status: response.status, media,
          controller_id_sha256: Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('') };
      });
      receipt.authenticated_read_status = readback.status;
      receipt.controller_id_sha256 = readback.controller_id_sha256;
      receipt.blocked_page_requests = blockedAttempts;
      check(readback.status === 200 && readback.controller_id_sha256 && blockedAttempts === 0,
        'authenticated controller read or outbound policy did not match');
      receipt.phase = 'complete';
      receipt.result = 'AUTHENTICATED_READ_ONLY_OBSERVED';
    } catch {
      // Playwright failures can include the account values used in a fill. Retain the phase and status only.
    } finally {
      await context.close();
    }
    return receipt;
  }

  const normal = await observe(false);
  const failed = await observe(true);
  const authenticated = normal.rendered === 'FIRST_RUN' && normal.initialization_route_status === 409 ?
    await observeAuthenticated() : { result: 'AUTH_NOT_TESTED', phase: 'cold-state-mismatch' };
  return { schema: 'foundry.garm-rendered-webui.v1', chromium: browser.version(), normal, failed,
    authentication: authenticated.result, authenticated,
    classification: normal.rendered === 'FIRST_RUN' && normal.initialization_route_status === 409 ?
      'RENDERED_FIRST_RUN_OBSERVED' : 'RENDERED_INITIALIZATION_STATE_MISMATCH' };
}
