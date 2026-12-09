// Isolated presentation checks. All API responses are synthetic; no database writes or LLM calls.
import { chromium } from 'playwright-core';
import { mkdirSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
const base = process.env.SHOPSYNC_UI_URL || 'http://127.0.0.1:5173';
const output = resolve('data/verification/rebrand');
mkdirSync(output, { recursive: true });
const owner = { id: '123456789012345678901234', name: 'Demo Owner', business_name: 'Studio Supply', email: 'owner@example.com' };
const products = [{ id: 'a'.repeat(32), name: 'Everyday Cotton Shirt', sku: 'SHIRT-01', price_cents: 150000, stock_qty: 12 }, { id: 'b'.repeat(32), name: 'Canvas Everyday Tote', sku: 'TOTE-02', price_cents: 120000, stock_qty: 8 }];
const orders = [{ id: 'ABCDEF0123456789', status: 'CONFIRMED', customer_name: 'Example Buyer', customer_phone: '923001234567', total_cents: 150000, payment_method: 'COD', payment_status: 'UNPAID', delivery_address: 'Example delivery address', items: [{ name: 'Everyday Cotton Shirt', quantity: 1, price_cents: 150000 }] }];
const checks = [], errors = [];
const browser = await chromium.launch({ channel: 'msedge', headless: true });
try {
  const page = await browser.newPage();
  page.on('pageerror', e => { errors.push(e.message); console.log('PAGE ERROR:', e.message); });
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith('/api/')) return route.continue();
    let json = { items: [] };
    if (path === '/api/account/signup-status') json = { signup_available: false };
    else if (path === '/api/account/login') json = { access_token: 'synthetic-ui-token', owner };
    else if (path === '/api/account/settings') json = { business_profile: { name: owner.business_name, contact: '', address: '' }, agent_settings: { customer_commerce: true, inventory_logistics: true }, thresholds: { low_stock: 5, high_risk_score: 50 } };
    else if (path === '/api/products') json = products;
    else if (path === '/api/orders') json = orders;
    else if (path === '/api/finance') json = {};
    else if (path === '/api/audit' || path === '/api/notifications') json = [];
    else if (path === '/api/storefront') json = { brand_name: owner.business_name, products, whatsapp_confirmation_available: false, whatsapp_chat: { available: false, phone_number: null } };
    else if (path === '/api/owner/chat/conversations') json = { items: [], has_more: false };
    else if (path === '/api/owner/events') json = { events: [], pending: 0 };
    else if (path === '/api/staff/login') json = { access_token: 'synthetic-staff-token', staff: { name: 'Demo Staff', email: 'staff@example.com', permissions: ['inventory', 'orders'] } };
    else if (path === '/api/staff/products') json = { items: products };
    else if (path === '/api/staff/orders') json = { items: orders };
    else if (path.includes('/tcs') && path.endsWith('/status')) json = { ready: false, missing: ['Synthetic visual fixture: courier not connected'] };
    else if (path === '/api/health') json = { status: 'ok', demo_mode: true };
    else if (path === '/api/integrations/whatsapp' || path === '/api/integrations/whapi') json = { status: 'not_connected' };
    else if (path === '/api/integrations/whapi/webhook') json = { provider_configured: false, delivery_verified: false };
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(json) });
  });
  async function capture(name, width = 1440) {
    await page.setViewportSize({ width, height: 1000 });
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }));
    await page.screenshot({ path: resolve(output, name + '.png'), fullPage: true });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 2);
    checks.push({ name, noHorizontalOverflow: !overflow });
    if (overflow) console.log('OVERFLOW', name, await page.evaluate(() => [...document.querySelectorAll('body *')].filter(e => e.getBoundingClientRect().right > innerWidth + 2).slice(0, 7).map(e => e.className)));
  }
  await page.goto(base + '/welcome');
  await page.getByRole('heading', { name: /Less switching/ }).waitFor();
  await capture('landing-desktop'); await capture('landing-mobile', 390);
  await page.goto(base + '/');
  await page.getByRole('heading', { name: 'Everyday Cotton Shirt', exact: true }).waitFor();
  await capture('shop-desktop'); await capture('shop-mobile', 390);
  await page.getByRole('button', { name: 'Add to cart', exact: true }).first().click();
  checks.push({ name: 'cart-interaction', passed: await page.getByRole('link', { name: 'Your cart (1)' }).count() === 1 });
  for (const [id,name] of [['storefront-cart','Your cart (1)'],['customer-account','Sign in'],['storefront-orders','Your orders'],['storefront-conversation','Messages']]) {
    await page.getByRole('navigation', { name: 'Shop navigation' }).getByRole('link', { name, exact: true }).click();
    await page.waitForURL('**/#' + id);
    await capture('shop-' + id + '-desktop'); await capture('shop-' + id + '-mobile', 390);
  }
  await page.getByRole('button', { name: 'Continue shopping' }).click();
  checks.push({ name: 'cart-state-preserved-across-modules', passed: await page.getByRole('link', { name: 'Your cart (1)' }).count() === 1 });
  await page.goto(base + '/staff');
  await capture('staff-mobile', 390); await capture('staff-desktop');
  await page.getByRole('button', { name: 'Use invitation', exact: true }).click();
  checks.push({ name: 'staff-invitation', passed: await page.getByLabel('Private invitation code').isVisible() });
  await page.getByRole('button', { name: 'Log in', exact: true }).first().click();
  await page.getByLabel('Staff email').fill('staff@example.com');
  await page.getByLabel('Password', { exact: true }).fill('Synthetic-password-123');
  await page.locator('form.auth-form').getByRole('button', { name: 'Log in', exact: true }).click();
  await page.getByRole('heading', { name: 'Inventory restock', exact: true }).waitFor();
  await capture('staff-workspace-desktop'); await capture('staff-workspace-mobile', 390);
  await page.goto(base + '/owner');
  await capture('owner-login-desktop'); await capture('owner-login-mobile', 390);
  await page.getByLabel('Email', { exact: true }).fill(owner.email);
  await page.getByLabel('Password', { exact: true }).fill('Synthetic-password-123');
  await page.locator('form.auth-form').getByRole('button', { name: 'Log in', exact: true }).click();
  await page.getByRole('heading', { name: 'Business overview', exact: true }).waitFor();
  for (const [id,label] of [['overview','Overview'],['assistant','Owner chat'],['products','Products & inventory'],['orders','Orders'],['inbox','Customer inbox'],['activity','Agent activity'],['settings','Settings & team']]) {
    await page.setViewportSize({ width: 1440, height: 1000 });
    const nav = page.getByRole('navigation', { name: 'Owner workspace navigation' });
    await nav.getByRole('button', { name: label, exact: true }).click();
    await page.waitForURL('**/owner#' + id);
    if (id === 'settings') await page.getByRole('heading', { name: 'Business profile', exact: true }).waitFor();
    if (id === 'products') {
      await page.locator('.product-create-disclosure > summary').click();
      checks.push({ name: 'products-module', passed: await page.getByRole('heading', { name: 'Add product', exact: true }).isVisible() });
      await page.locator('.product-create-disclosure > summary').click();
    }
    await capture('owner-' + id + '-desktop'); await capture('owner-' + id + '-mobile', 390);
  }
  await page.getByRole('navigation', { name: 'Settings sections' }).getByRole('button', { name: 'Team', exact: true }).click();
  checks.push({ name: 'team-navigation', passed: await page.getByRole('heading', { name: 'Staff access', exact: true }).isVisible() });
  for (const [label,heading] of [['Agents','Available agents'],['Order rules','Order and stock rules'],['Security','Change password'],['Connections','WhatsApp Business API'],['History','Settings history']]) {
    await page.getByRole('navigation', { name: 'Settings sections' }).getByRole('button', { name: label, exact: true }).click();
    checks.push({ name: 'settings-' + label, passed: await page.getByRole('heading', { name: heading, exact: true }).isVisible() });
  }
  await page.goBack();
  checks.push({ name: 'owner-back-navigation', passed: await page.getByRole('navigation', { name: 'Owner workspace navigation' }).getByRole('button', { name: 'Agent activity', exact: true }).getAttribute('aria-current') === 'page' });
} finally { await browser.close(); }
writeFileSync(resolve(output, 'results.json'), JSON.stringify({ checks, errors, syntheticResponses: true, databaseWrites: false, liveLlmCalls: false }, null, 2));
console.log(JSON.stringify({ checks: checks.length, failures: checks.filter(x => x.passed === false || x.noHorizontalOverflow === false), errors, output }, null, 2));
if (errors.length || checks.some(x => x.passed === false || x.noHorizontalOverflow === false)) process.exitCode = 1;
