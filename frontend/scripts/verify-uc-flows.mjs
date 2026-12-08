// Real Chrome + FastAPI + replica-set MongoDB. No user account or DB is touched.
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { mkdirSync, openSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const run = randomUUID().replaceAll('-', '');
const database = 'shopsync_ui_verification_' + run;
const output = join(root, 'data/verification', run);
mkdirSync(output, { recursive: true });
const api = 'http://127.0.0.1:18000';
const site = 'http://127.0.0.1:5175';
const environment = { ...process.env, MONGODB_URI: 'mongodb://127.0.0.1:27017/?directConnection=true', MONGODB_DB: database, FRONTEND_ORIGINS: JSON.stringify([site]), LLM_PROVIDER: 'ollama', LANGSMITH_TRACING: 'false', WHATSAPP_LIVE_ENABLED: 'false', SMTP_HOST: '127.0.0.1', SMTP_PORT: '1025' };
delete environment.SHOPSYNC_DB;
const python = join(root, '.venv/Scripts/python.exe');
const processes = [];
const results = [];
let browser;
let owner;
const password = 'Synthetic-verification-123!';
const recoveryOnly = process.argv.includes('--recovery-only');
function start(command, args, cwd, env, name) {
  const log = openSync(join(output, name + '.log'), 'w');
  const process = spawn(command, args, { cwd, env, windowsHide: true, stdio: ['ignore', log, log] });
  processes.push(process);
  return process;
}
async function ready(url) {
  for (let attempt = 0; attempt < 45; attempt++) {
    try { if ((await fetch(url, { signal: AbortSignal.timeout(2000) })).ok) return; } catch {}
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  throw new Error('Test service did not start: ' + url);
}
async function step(name, action) {
  const start = performance.now();
  await action();
  results.push({ name, status: 'passed', seconds: Math.round((performance.now() - start) / 10) / 100 });
  console.log('PASS ' + name);
}
async function call(path, token, body, method = body ? 'POST' : 'GET') {
  const response = await fetch(api + path, { method, headers: { ...(token ? { Authorization: 'Bearer ' + token } : {}), ...(body ? { 'Content-Type': 'application/json' } : {}) }, ...(body ? { body: JSON.stringify(body) } : {}) });
  const result = await response.json();
  assert(response.ok, `${path}: ${response.status} ${JSON.stringify(result)}`);
  return result;
}
async function recoveryCode(address) {
  for (let attempt = 0; attempt < 20; attempt++) {
    const inbox = await (await fetch('http://127.0.0.1:8025/api/v1/messages')).json();
    const message = (inbox.messages || []).find((item) => item.Subject?.includes('password recovery') && JSON.stringify(item.To).includes(address));
    if (message) {
      const body = await (await fetch('http://127.0.0.1:8025/api/v1/message/' + encodeURIComponent(message.ID))).json();
      const code = body.Text?.match(/one-time code:\s*([A-Za-z0-9_-]{32,128})/)?.[1];
      if (code) return code;
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error('Recovery email did not arrive in the local test inbox');
}
try {
  // Refuse to consume an unrelated service's owner slot if test ports are in use.
  for (const url of [api + '/api/health', site]) {
    let occupied = false;
    try { await fetch(url, { signal: AbortSignal.timeout(1000) }); occupied = true; } catch {}
    assert(!occupied, 'Verification port already in use: ' + url);
  }
  start(python, ['-m', 'uvicorn', 'backend.app.main:app', '--host', '127.0.0.1', '--port', '18000'], root, environment, 'backend');
  start(process.execPath, [join(root, 'frontend/node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--port', '5175', '--strictPort'], join(root, 'frontend'), { ...environment, VITE_API_BASE_URL: api }, 'frontend');
  await Promise.all([ready(api + '/api/health'), ready(site)]);
  browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const errors = [];
  context.on('page', (page) => page.on('pageerror', (error) => errors.push(error.message)));
  owner = await context.newPage();
  owner.on('dialog', (dialog) => dialog.accept(dialog.type() === 'prompt' ? 'Synthetic review reason' : undefined));
  owner.setDefaultTimeout(20000);
  let token;
  await step('UC-1 owner registration and durable settings', async () => {
    await owner.goto(site + '/owner');
    await owner.getByRole('button', { name: 'Create account', exact: true }).click();
    await owner.locator('#owner-name').fill('Synthetic Owner');
    await owner.locator('#brand-name').fill('Verification Shop');
    await owner.locator('#owner-email').fill(`owner-${run}@example.com`);
    await owner.locator('#owner-password').fill(password);
    const registration = owner.waitForResponse((response) => response.url().endsWith('/api/account/signup') && response.request().method() === 'POST');
    await owner.getByRole('button', { name: 'Create owner account', exact: true }).click();
    const response = await registration;
    assert.equal(response.status(), 201);
    token = (await response.json()).access_token;
    await owner.locator('#business-delivery-options').fill('Delivery within Lahore in 2 business days. PKR 200 delivery.');
    await owner.getByRole('button', { name: 'Save profile', exact: true }).click();
    await owner.getByText('Business profile saved.', { exact: true }).waitFor();
    await owner.getByLabel('Review every order before booking').check();
    await owner.getByRole('button', { name: 'Save order and stock rules' }).click();
    await owner.getByText('Order and stock rules saved.', { exact: true }).waitFor();
    assert.equal((await call('/api/account/settings', token)).approval_rules.review_all_orders, true);
    for (const provider of ['Facebook', 'Instagram', 'Courier', 'Payment']) {
      const connection = owner.getByRole('form', { name: provider + ' connection' });
      await connection.getByRole('button', { name: 'Connect ' + provider, exact: true }).click();
      await connection.getByText(/Connected to local sandbox/).waitFor();
    }
    const courier = owner.getByRole('form', { name: 'Courier connection' });
    await courier.getByRole('button', { name: 'Disconnect Courier' }).click();
    await courier.getByText('Not connected', { exact: true }).waitFor();
    await owner.screenshot({ path: join(output, 'owner-settings.png'), fullPage: true });
  });
  if (!recoveryOnly) {
  let productId;
  let orderId;
  await step('UC-4 manual draft, policy approval, atomic stock and cancellation', async () => {
    await owner.getByRole('button', { name: 'Orders', exact: true }).click();
    const product = owner.locator('form').filter({ has: owner.getByRole('heading', { name: 'Add product', exact: true }) });
    await product.getByLabel('Name', { exact: true }).fill('Canvas bag');
    await product.getByLabel('Price (PKR)').fill('1200');
    await product.getByLabel('Stock', { exact: true }).fill('8');
    await product.getByRole('button', { name: 'Add product', exact: true }).click();
    await owner.locator('.feature-list-item strong').filter({ hasText: 'Canvas bag' }).first().waitFor();
    productId = (await call('/api/products', token))[0].id;
    const manual = owner.getByRole('form', { name: 'Create manual order' });
    await manual.getByLabel('Customer name', { exact: true }).fill('Manual Customer');
    await manual.getByLabel('Customer phone').fill('923001234567');
    await manual.getByLabel('Order product 1').selectOption(productId);
    await manual.getByLabel('Order delivery address').fill('Test Street, Lahore');
    await manual.getByRole('button', { name: 'Create order draft' }).click();
    await owner.getByText(/Draft [A-F0-9]{16} saved/).waitFor();
    orderId = (await call('/api/orders', token))[0].id;
    const order = owner.locator('article').filter({ hasText: orderId });
    await order.getByRole('button', { name: 'Confirm', exact: true }).click();
    await order.getByText('RISK HOLD', { exact: true }).waitFor();
    assert.equal((await call('/api/products', token))[0].stock_qty, 8);
    // The UI uses a reason prompt for the owner's risk decision.
    await order.getByRole('button', { name: /Approve|Release/ }).first().click();
    await order.getByText('CONFIRMED', { exact: true }).waitFor();
    assert.equal((await call('/api/products', token))[0].stock_qty, 7);
    await order.getByRole('button', { name: /Cancel/ }).click();
    await order.getByText('CANCELLED', { exact: true }).waitFor();
    assert.equal((await call('/api/products', token))[0].stock_qty, 8);
    await owner.screenshot({ path: join(output, 'orders-desktop.png'), fullPage: true });
  });
  await step('UC-1 limited staff invitation, stock permission and revocation', async () => {
    await owner.getByRole('button', { name: 'Settings', exact: true }).click();
    const staffEmail = `staff-${run}@example.com`;
    await owner.locator('#staff-invite-email').fill(staffEmail);
    await owner.getByRole('button', { name: 'Create invitation' }).click();
    const invitation = await owner.locator('.staff-code').innerText();
    const staff = await context.newPage();
    await staff.goto(site + '/staff');
    await staff.getByRole('button', { name: 'Use invitation' }).click();
    await staff.locator('#staff-invite-code').fill(invitation);
    await staff.locator('#staff-name').fill('Synthetic Staff');
    await staff.locator('#staff-email').fill(staffEmail);
    await staff.locator('#staff-password').fill(password);
    const [registration] = await Promise.all([
      staff.waitForResponse((response) => response.url().endsWith('/api/staff/signup') && response.request().method() === 'POST'),
      staff.getByRole('button', { name: 'Create staff account' }).click(),
    ]);
    assert.equal(registration.status(), 201);
    const staffToken = (await registration.json()).access_token;
    await staff.getByLabel('Add quantity').fill('1');
    await staff.getByRole('button', { name: 'Add stock', exact: true }).click();
    await staff.getByText('Stock updated.', { exact: true }).waitFor();
    assert.equal((await call('/api/products', token))[0].stock_qty, 9);
    const forbidden = await fetch(api + '/api/account/settings', { headers: { Authorization: 'Bearer ' + staffToken } });
    assert([401, 403].includes(forbidden.status));
    await staff.setViewportSize({ width: 390, height: 844 });
    await staff.screenshot({ path: join(output, 'staff-mobile.png'), fullPage: true });
    assert(await staff.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
    await owner.getByRole('button', { name: 'Refresh staff', exact: true }).click();
    await owner.locator('.staff-list li').filter({ hasText: staffEmail }).waitFor();
    await Promise.all([
      owner.waitForResponse((response) => response.url().endsWith('/deactivate') && response.request().method() === 'POST'),
      owner.locator('.staff-list li').filter({ hasText: staffEmail }).getByRole('button', { name: 'Remove access' }).click(),
    ]);
    const revoked = await fetch(api + '/api/staff/products', { headers: { Authorization: 'Bearer ' + staffToken } });
    assert([401, 403].includes(revoked.status));
    await staff.close();
  });
  const customer = await context.newPage();
  customer.setDefaultTimeout(20000);
  let customerToken;
  await step('UC-3 customer account and grounded bilingual business chat', async () => {
    await customer.goto(site);
    const account = customer.locator('#customer-account');
    await account.getByRole('button', { name: 'Create account', exact: true }).click();
    await account.getByLabel('Full name').fill('Synthetic Customer');
    await account.getByLabel('Email', { exact: true }).fill(`customer-${run}@example.com`);
    await account.getByLabel('Password', { exact: true }).fill(password);
    const [registration] = await Promise.all([
      customer.waitForResponse((response) => response.url().includes('/signup') && response.request().method() === 'POST'),
      account.locator('form').getByRole('button', { name: 'Create account', exact: true }).click(),
    ]);
    customerToken = (await registration.json()).access_token;
    await account.getByText('Welcome back, Synthetic Customer', { exact: true }).waitFor();
    for (const message of ['What is the price of Canvas bag?', 'Canvas bag ki qeemat kya hai?', 'Canvas bag کی قیمت کیا ہے؟']) {
      await customer.locator('#storefront-message').fill(message);
      const started = performance.now();
      const [response] = await Promise.all([
        customer.waitForResponse((response) => response.request().method() === 'POST' && response.url().includes('/messages')),
        customer.locator('#storefront-conversation').getByRole('button', { name: 'Ask ShopSync AI' }).click(),
      ]);
      assert.equal(response.status(), 200);
      const receipt = await response.json();
      results.push({ name: 'Customer reply', milliseconds: Math.round(performance.now() - started), ai_mode: receipt.conversation?.ai_mode, language: receipt.conversation?.language });
      await customer.locator('#storefront-conversation').getByRole('button', { name: 'Ask ShopSync AI' }).waitFor({ state: 'visible' });
      await customer.locator('#storefront-message').waitFor({ state: 'visible' });
    }
    await customer.screenshot({ path: join(output, 'customer-desktop.png'), fullPage: true });
    await customer.setViewportSize({ width: 390, height: 844 });
    await customer.screenshot({ path: join(output, 'customer-mobile.png'), fullPage: true });
    assert(await customer.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), 'Customer page overflows mobile viewport');
  });
  let customerOrderId;
  await step('UC-4 customer checkout, owner review and received return', async () => {
    const checkout = customer.locator('.storefront-request-form');
    await checkout.getByLabel('Phone number', { exact: true }).fill('03001234567');
    await checkout.locator('.storefront-phone__toggle').click();
    await customer.locator('#storefront-product-' + productId).getByRole('button', { name: 'Add to cart', exact: true }).click();
    await checkout.getByLabel('Delivery address', { exact: true }).fill('Synthetic Street, Lahore');
    await checkout.getByRole('button', { name: 'Prepare browser checkout' }).click();
    await customer.getByRole('button', { name: 'Confirm this order' }).click();
    customerOrderId = (await call('/api/orders', token)).find((order) => order.channel === 'storefront').id;
    await owner.getByRole('button', { name: 'Orders', exact: true }).click();
    const order = owner.locator('article').filter({ hasText: customerOrderId });
    await order.getByRole('button', { name: 'Approve order' }).click();
    await order.getByText('CONFIRMED', { exact: true }).waitFor();
    await order.getByRole('button', { name: 'Mark shipped' }).click();
    await order.getByText('SHIPPED', { exact: true }).waitFor();
    await customer.getByRole('button', { name: 'Refresh orders' }).click();
    const privateOrder = customer.locator('.storefront-order').filter({ hasText: customerOrderId });
    await privateOrder.getByRole('button', { name: 'Request return' }).click();
    await privateOrder.getByLabel('Reason for return').fill('Item does not fit');
    await privateOrder.getByRole('button', { name: 'Send request' }).click();
    await owner.getByRole('button', { name: 'Refresh', exact: true }).click();
    await order.getByRole('button', { name: 'Approve request' }).click();
    assert.equal((await call('/api/products', token))[0].stock_qty, 8);
    await order.getByRole('button', { name: 'Item accepted', exact: true }).click();
    await order.getByText(/RETURN.*COMPLETED/).waitFor();
    assert.equal((await call('/api/products', token))[0].stock_qty, 9);
    const returned = await call('/api/orders/' + customerOrderId, token);
    assert.equal(returned.return_request.status, 'COMPLETED');
  });
  await step('UC-3 complaint routing, owner handover and customer reply', async () => {
    await customer.locator('#storefront-complaint').fill('My parcel was delayed. Please ask the owner to review.');
    await customer.getByRole('button', { name: 'Report complaint', exact: true }).click();
    await owner.getByRole('button', { name: /^Customer inbox/ }).click();
    await owner.getByRole('button').filter({ hasText: 'Synthetic Customer' }).first().click();
    await owner.locator('#inbox-owner-reply').fill('I have reviewed your delivery complaint and will follow up.');
    await owner.getByRole('button', { name: 'Reply to web customer' }).click();
    await customer.getByRole('button', { name: 'Refresh replies' }).click();
    await customer.locator('#storefront-conversation').getByText('I have reviewed your delivery complaint and will follow up.', { exact: true }).waitFor();
    await owner.setViewportSize({ width: 390, height: 844 });
    await owner.screenshot({ path: join(output, 'owner-mobile.png'), fullPage: true });
    assert(await owner.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
    await owner.setViewportSize({ width: 1440, height: 1000 });
  });
  await step('UC-2 actual local AI routing and saved combined response', async () => {
    const started = performance.now();
    const result = await call('/api/owner/chat', token, { message: 'Show products, stock and recent orders', client_request_id: randomUUID() });
    results.push({ name: 'Actual owner request timing', milliseconds: Math.round(performance.now() - started), mode: result.mode, routing_seconds: result.routing_seconds });
    assert.equal(result.mode, 'ollama', 'A fallback is not a completed real-AI acceptance check');
    assert.match(result.reply, /Canvas bag/);
    assert.match(result.reply, new RegExp(orderId));
    assert(result.routing_seconds <= 3, 'Owner routing exceeded the 3-second target');
  });
  await step('NFR-2 complete local customer removal preserves anonymous finance', async () => {
    await owner.getByRole('button', { name: 'Remove customer account and closed-order contact data' }).click();
    await owner.getByText('Select a conversation to see its messages.', { exact: true }).waitFor();
    const removed = await call('/api/orders/' + customerOrderId, token);
    assert.equal(removed.delivery_address, 'Removed');
    const session = await fetch(api + '/api/storefront/accounts/me', { headers: { Authorization: 'Bearer ' + customerToken } });
    assert([401, 403].includes(session.status));
  });
  }
  await step('UC-1 emailed recovery, new login and old-session revocation', async () => {
    await owner.getByRole('button', { name: 'Log out', exact: true }).click();
    await owner.getByRole('button', { name: 'Forgot password?', exact: true }).click();
    await owner.locator('#owner-email').fill(`owner-${run}@example.com`);
    await owner.getByRole('button', { name: 'Email reset code' }).click();
    const code = await recoveryCode(`owner-${run}@example.com`);
    await owner.locator('#owner-reset-code').fill(code);
    await owner.locator('#owner-password').fill(password + '-new');
    await owner.locator('#owner-confirm-password').fill(password + '-new');
    await owner.getByRole('button', { name: 'Reset password', exact: true }).click();
    await owner.getByText('Password changed. Log in with your new password.', { exact: true }).waitFor();
    await owner.locator('#owner-password').fill(password + '-new');
    await owner.locator('form').getByRole('button', { name: 'Log in', exact: true }).click();
    await owner.locator('#brand-name').waitFor();
    assert.equal(await owner.locator('#brand-name').inputValue(), 'Verification Shop');
    const revoked = await fetch(api + '/api/account/settings', { headers: { Authorization: 'Bearer ' + token } });
    assert([401, 403].includes(revoked.status));
    await owner.screenshot({ path: join(output, 'recovery-success.png'), fullPage: true });
  });
  assert.deepEqual(errors, [], 'Browser JavaScript errors');
} catch (error) {
  results.push({ status: 'failed', error: error.message });
  if (owner) await owner.screenshot({ path: join(output, 'failure.png'), fullPage: true }).catch(() => {});
  console.error(error.stack);
  process.exitCode = 1;
} finally {
  if (browser) await browser.close();
  for (const process of processes) process.kill();
  await new Promise((resolve) => setTimeout(resolve, 500));
  const cleanup = spawnSync(python, ['-m', 'backend.scripts.cleanup_verification', database], { cwd: root, env: environment, windowsHide: true, encoding: 'utf8' });
  results.push({ name: 'Disposable database cleanup', status: cleanup.status === 0 ? 'passed' : 'failed' });
  writeFileSync(join(output, 'results.json'), JSON.stringify(results, null, 2));
  console.log('Verification evidence: ' + output);
}
