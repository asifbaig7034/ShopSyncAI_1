import { createServer } from 'vite';
import { chromium } from 'playwright-core';
import assert from 'node:assert/strict';
const html=`<div id="root"></div><script type="module">
import React from '/node_modules/.vite/deps/react.js';
import ReactDOM from '/node_modules/.vite/deps/react-dom_client.js';
import ConversationsPage from '/src/features/inbox/ConversationsPage.jsx';

ReactDOM.createRoot(document.getElementById('root')).render(React.createElement(ConversationsPage,{token:'test-only'}));
</script>`;
const server=await createServer({server:{host:'127.0.0.1',port:5182,strictPort:true},plugins:[{name:'agent-inbox-check',configureServer(s){s.middlewares.use('/__agent-check',async(req,res)=>{res.setHeader('Content-Type','text/html');res.end(await s.transformIndexHtml('/__agent-check',html));});}}]});
let browser;
try {
 await server.listen();browser=await chromium.launch({channel:'msedge',headless:true});
 const page=await browser.newPage({viewport:{width:390,height:844}});page.setDefaultTimeout(20000);page.on('pageerror',e=>console.log('PAGEERROR',e.message));
 const conversation={id:'agent-ui-thread',channel:'storefront',customer_id:'shop-test',customer_name:'Agent Customer',mode:'bot',language:'ur',ai_mode:'agentic',updated_at:new Date().toISOString(),last_message:{text:'قیمت کیا ہے؟'},messages:[{id:'q1',role:'customer',text:'قیمت کیا ہے؟',created_at:new Date().toISOString()},{id:'a1',role:'assistant',text:'Cotton Tee - PKR 1,500.00؛ اسٹاک 5',created_at:new Date().toISOString()}]};
 await page.route('**/api/**',async route=>{
  const path=new URL(route.request().url()).pathname;
  if(!path.startsWith('/api/'))return route.continue();
  await route.fulfill({json:path==='/api/conversations'?{items:[conversation]}:path.includes('customer-complaints')?{items:[]}:{conversation}});
 });
 await page.goto('http://127.0.0.1:5182/__agent-check',{waitUntil:'domcontentloaded',timeout:20000});
 await page.getByText('AI with verified business tools',{exact:false}).waitFor();
 assert.equal(await page.getByText('Cotton Tee - PKR 1,500.00؛ اسٹاک 5',{exact:true}).count(),1);
 assert.equal(await page.getByRole('button',{name:'Review as owner'}).count(),1);
 console.log('PASS: mobile inbox renders agent mode, Urdu messages and owner takeover control (mock API).');
} finally {await browser?.close();await server.close();}
