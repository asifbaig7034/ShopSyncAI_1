# ShopSync AI — design audit and rebrand

## Scope

Presentation and client-side navigation only. Existing API routes, requests, authorization, database operations, business rules, checkout and approval requirements remain in place. Backend changes already present in this checkout predate this design task and are outside its scope.

## Findings and implemented action items

| Finding | Rebranding action | Status |
| --- | --- | --- |
| No product introduction or clear entry points for different roles | Add `/welcome` with platform overview, workflow and customer/owner/staff destinations | Implemented |
| Owner opened directly into settings rather than a purposeful home | Introduce business overview using existing order reads and workspace shortcuts | Implemented |
| Navigation detached from the working area; no distinct product inventory destination | Persistent owner sidebar with overview, chat, inbox, products, orders, activity and settings | Implemented |
| Browser back/forward did not reflect owner modules | Hash-based module navigation; no authentication storage changes | Implemented |
| Product creation, inventory and fulfilment competed on one screen | Present existing catalogue and order controls in separate owner views | Implemented |
| Customer account, catalogue, checkout and support formed one long page | Distinct customer module views, active navigation and a continue-shopping route | Implemented |
| Switching modules risked losing context | Keep customer sections mounted to preserve cart and in-progress forms | Implemented |
| Repeated low-contrast green surfaces obscured hierarchy | White/porcelain surfaces, dark ink text, cobalt actions and semantic status colours | Implemented |
| No shared visual language for brand, icons and workspace cards | Shared SVG brand, outline icon component, overview cards and semantic design tokens | Implemented |
| Dense settings lacked a clear map | Focused section navigation for business, agents, rules, team, security, connections and history | Implemented |
| Authentication offered little context and inconsistent hierarchy | Dedicated owner sign-in composition; consistent fields, buttons and staff account states | Implemented |
| Small screens depended on compressed desktop layouts | Responsive navigation, stacked forms/cards and mobile workspace layouts | Implemented |
| Actions and status looked visually similar | Standard primary/secondary/quiet/destructive controls and informative disabled states | Implemented |
| Focus, motion and heading hierarchy needed attention | Visible keyboard focus, skip links, reduced-motion styles, readable headings and labelled SVG decoration | Implemented |

## Design direction

The installed UI UX Pro Max search recommended a commerce operations **app shell**, **Minimalism & Swiss Style**, high-contrast typography and grid-based hierarchy. These match the existing React/Vite commerce application. The rebrand uses cobalt `#2455d6`, ink `#172b3a`, canvas `#f4f6f8`, white cards and restrained borders. No new UI libraries, external fonts, tracking services, fabricated sales figures or paid image assets were introduced.

The landing platform illustration is explicitly labelled as an illustration. Business overview counts come from existing API reads; unknown order values display a dash. The existing shop remains at `/`; `/welcome` adds an introduction without replacing its URL.

## Page map

- `/welcome` — product introduction and role entry points
- `/` — customer shop, with hash destinations for products, account, cart, orders and messages
- `/owner` — existing owner authentication; after sign-in, overview, assistant, products, orders, inbox, activity and settings
- `/staff` — existing staff authentication, invitation, recovery and authorized inventory/shipment workspace

## Verification

Run `node frontend/scripts/verify-design.mjs` from the repository root with Vite running. It intercepts all API requests with synthetic fixtures, makes no database writes or live LLM calls, and checks desktop/mobile rendering, module navigation, cart persistence, staff invitation/sign-in presentation, settings team navigation and browser back behavior. Screenshots and results are written to ignored `data/verification/rebrand/`.

The script is a presentation regression check; it does not claim to retest payment providers, WhatsApp delivery, courier booking, authentication security or other backend behavior. Real data and credentials are never placed in screenshots from this script.
