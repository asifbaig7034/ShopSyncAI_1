import { createServer } from 'vite';
import { chromium } from 'playwright-core';
import assert from 'node:assert/strict';
const html=`<div id="root"></div><script type="module">
import React from '/node_modules/.vite/deps/react.js';
import ReactDOM from '/node_modules/.vite/deps/react-dom_client.js';
import TcsShipment from '/src/features/orders/TcsShipment.jsx';
const order={id:'UI-ORDER',status:'CONFIRMED',payment_method:'COD'};
if(location.search){order.status='SHIPMENT_PENDING';order.courier_shipment={status:'UNCERTAIN',consignment:null};}
ReactDOM.createRoot(document.getElementById('root')).render(React.createElement(TcsShipment,{token:'test',order,onUpdated:async()=>{}}));
</script>`;
const server=await createServer({server:{host:'127.0.0.1',port:5181,strictPort:true},plugins:[{name:'tcs-check',configureServer(s){s.middlewares.use('/__tcs-check',async(req,res)=>{res.setHeader('Content-Type','text/html');res.end(await s.transformIndexHtml('/__tcs-check',html));});}}]});
let browser;
try{
 await server.listen();browser=await chromium.launch({channel:'chrome',headless:true});
 const page=await browser.newPage({viewport:{width:390,height:844}});let booking;page.on('pageerror',e=>console.log('PAGEERROR',e.message));page.on('console',m=>{if(m.type()==='error')console.log('CONSOLE',m.text());});page.setDefaultTimeout(8000);
 await page.route('**/api/**',async r=>{if(!new URL(r.request().url()).pathname.startsWith('/api/'))return r.continue();if(r.request().url().endsWith('/tcs/book'))booking=r.request().postDataJSON();await r.fulfill({json:{ready:true,missing:[]}});});
 page.on('dialog',d=>d.accept());
 await page.goto('http://127.0.0.1:5181/__tcs-check');
 await page.getByLabel('Destination city').fill('Lahore');await page.getByLabel('Consignee email').fill('buyer@example.com');
 await page.getByRole('button',{name:'Book TCS COD shipment'}).click();
 await page.waitForFunction(()=>document.querySelector('button')?.disabled===false);
 assert.equal(booking.destination_city,'Lahore');assert.equal(booking.weight,1);
 await page.goto('http://127.0.0.1:5181/__tcs-check?uncertain');
 await page.getByRole('button',{name:'Recover booking from TCS reference'}).waitFor();
 assert.equal(await page.getByRole('button',{name:'Book TCS COD shipment'}).count(),0);
 console.log('PASS: mobile TCS booking form and uncertain recovery UI, mocked API.');
}finally{await browser?.close();await server.close();}
