# Whapi.Cloud ko ShopSync AI se connect karna

Whapi.Cloud **Meta WhatsApp Business Platform API ka alternative provider** hai.
Is setup ke liye Meta Developers ka `API setup`, WABA ID aur Meta phone-number ID
zaroori nahi. Whapi ka channel apne WhatsApp Business mobile account se **Linked
devices** ke QR code ke zariye jorta hai. ShopSync ka existing Meta connection
aur us ki configuration alag rehti hai.

## 1. Project aur database chalayein

PowerShell mein apne **project root** par jayein (jahan `backend` aur
`frontend` folders hain). Existing `.env` mein working `MONGODB_URI` aur
`INTEGRATION_ENCRYPTION_KEY` honi chahiye; encryption key ko replace na karein,
warna pehle se saved tokens decrypt nahi honge. Live webhook/reply ke liye
persistent MongoDB aur chalta hua FastAPI backend zaroori hain.

```powershell
Set-Location -LiteralPath 'D:\local disk E\ShopSyncAI_UC2_Working_Upgrade\shopsync-ai'
docker compose -p shopsync-ai up -d mongo
python -m pip install -r backend/requirements.txt
python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
```

Doosre PowerShell terminal mein isi root se frontend chalayein:

```powershell
npm --prefix frontend install
npm --prefix frontend run dev
```

Frontend ka jo localhost URL Vite dikhaye, woh khol kar **owner** account mein
sign in karein. `.env` mein `MONGODB_URI` badalne ke baad backend restart karein.
`WHATSAPP_LIVE_ENABLED=true` sirf existing **Meta** integration ke liye hai;
Whapi ka verified channel us setting se alag chalta hai.

## 2. Phone ko Whapi channel se jorein

1. [Whapi.Cloud dashboard](https://panel.whapi.cloud/) mein apna channel
   kholein/banayein. Channel ka QR code kholein.
2. **Apne business phone par WhatsApp Business** kholein. Android par
   three-dot menu → **Linked devices** → **Link a device**; iPhone par
   **Settings** → **Linked Devices** → **Link a Device**. Phone se Whapi ka
   QR scan karein. Is step ko phone ke Meta Business Suite app mein mat dhoondein.
3. Whapi dashboard mein channel ka status **AUTH** hone tak wait karein; QR ya
   LAUNCH ka matlab abhi account ready nahi. Usi channel ka **API token** copy
   karein. Token ko message, screenshot ya GitHub mein share na karein.
4. ShopSync owner dashboard → **Settings** → **Whapi.Cloud (WhatsApp linked
   device)** mein **Whapi channel token** paste karein aur **Connect Whapi
   channel** dabayein. Backend Whapi `/health` se channel aur
   linked business number verify karta hai. Saved token encrypted hota hai;
   form mein dobara poora token nazar nahi aayega.

Connect karte waqt ShopSync webhook ke liye ek alag, private secret banata
hai. Neeche diya gaya **Configure Whapi webhook** button saved channel token
aur secret ko backend par istemal karta hai; inhein dobara form mein paste
karne ki zaroorat nahi. Agar manual setup karna pade to secret connect ke
waqt sirf ek baar dikhaya jata hai. Use private jagah note karein; channel
token aur webhook secret do alag values hain.

## 3. Whapi ke webhook ko backend se jorein

`http://localhost:8000` Whapi ke servers ko reachable nahi hota. Backend ke
liye public, trusted **HTTPS** URL chahiye. Upar wali backend command ko
`127.0.0.1:8000` par chalne dein. Local testing ke liye
[Cloudflare Quick Tunnel](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)
se temporary HTTPS URL le sakte hain. [cloudflared install](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/)
karne ke baad doosre PowerShell terminal mein chalayein:

```powershell
cloudflared tunnel --url http://127.0.0.1:8000
```

Terminal mein `https://...trycloudflare.com` URL aayega. Quick Tunnel sirf
development/testing ke liye hai: process band hone par URL kaam nahi karta,
aur dobara chalane par hostname badal sakta hai. Production mein apne hosted
backend ka stable HTTPS URL istemal karein. **Frontend ka `:5173` URL webhook
nahi hai.**

Owner dashboard → **Settings** → **Whapi.Cloud** mein webhook URL ke liye
yeh poora address paste karein:

```text
https://YOUR_PUBLIC_HOST/api/webhooks/whapi
```

**Configure Whapi webhook** dabayein. ShopSync saved, encrypted token aur
secret se channel ke liye `Body` mode, `messages.post` aur `statuses.post`
events, aur private `X-ShopSync-Whapi-Secret` header configure karega. Token
ya secret dobara enter na karein. Settings ka `configured` result callback
registration batata hai; customer message ki delivery ka proof nahi. Tunnel
band ho ya URL badle to naya URL paste karke yehi button phir dabayein.

Agar automatic setup provider par fail ho, Whapi channel → **Settings** →
**Webhooks** mein manual fallback hai: upar wala poora HTTPS URL set karein,
**Body** mode, **messages.post** aur **statuses.post** select karein, aur
custom HTTP header mein yeh key/value add karein:

```text
X-ShopSync-Whapi-Secret: <ShopSync Connect screen par mila webhook secret>
```

Agar one-time secret pehle copy nahi kiya tha, saved channel token se dobara
**Connect Whapi channel** karein. Naya secret purane webhook ko invalidate
karega; phir automatic configuration dobara karein ya manual header update karein.

Webhook secret ko URL query, frontend source ya repository mein na rakhein.
Whapi connection ka saved token inbound webhook authenticate nahi karta;
ShopSync payload ka channel ID aur ye secret dono verify karta hai. **Path**
ya **Method** mode mein Whapi callback URL/method badal sakta hai; is
endpoint ke liye **Body** mode zaroor select karein. Webhook URL par apne
business phone ka number mat dalein.

## 4. Practical test

1. Owner Settings mein **Phone paired with Whapi** aur configured webhook URL
   dekhein; Whapi dashboard mein channel ka status **AUTH** verify karein.
2. **Doosre** WhatsApp number se linked business phone ko `Hello` bhejein;
   apne business phone ke self-messages ko incoming customer samajh kar use
   na karein.
3. Owner Settings mein authenticated customer message receive hone ka status
   check karein, phir ShopSync **Customer inbox** refresh karein. Nayi
   WhatsApp conversation mein exact customer query aur agent ka response
   dikhna chahiye; outbound delivery status ke liye `sent`/`delivered`/`read`
   receipt ka wait karein. Product ka naam ya budget pooch kar
   catalogue-backed reply test karein. Complaint bhej kar owner takeover
   aur owner reply test karein. Agar status update na ho, tunnel, Whapi
   webhook events aur custom header dobara check karein.
4. Owner Settings ka **Recheck saved channel** button account ka live `AUTH`
   status dobara check karta hai. Agar QR session disconnect ho jaye, Whapi
   par QR dobara scan karein. **Remove saved Whapi connection** ke baad
   naya webhook ya send na karein
   jab tak same channel ko phir connect na kar lein.

Whapi ke `accepted` ya `pending` send response ko customer tak delivery ka
proof na samjhein; `sent`/`delivered`/`read` delivery status ke liye webhook
events dekhein. **UC-4 ke WhatsApp se mutating order commands aur Meta-only
order templates Whapi par abhi enable nahi hain**; Whapi par aisa order command
owner handover banata hai. Customer queries, catalogue replies, complaints aur
owner inbox replies available hain. Existing Meta-only order path apni jagah
rehta hai.

Whapi webhook sirf us private customer chat ko inbox mein rakhta hai jahan
numeric sender aur usi number ka `@s.whatsapp.net` chat ID milta ho. Provider
agar sirf `@lid` ya group ID bheje to bina verified phone mapping ke customer
identity infer nahi ki jati; aise events inbox mein nazar nahi aayenge.

Whapi Cloud linked-device provider hai, official Meta Cloud API nahi. Phone ki
session/account status aur provider policies ka asar messaging par ho sakta
hai. QR scan aur private token ke bina ShopSync code install karna live number
connect nahi karta.

Provider references: [Whapi getting started](https://support.whapi.cloud/help-desk/getting-started/getting-started), [channel status](https://support.whapi.cloud/help-desk/receiving/webhooks/incoming-webhooks-format/account-and-device-status), [webhook setup](https://support.whapi.cloud/help-desk/receiving/webhooks), [delivery status](https://support.whapi.cloud/help-desk/receiving/webhooks/incoming-webhooks-format/sent-message).
