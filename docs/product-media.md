# Product pictures, videos and IDs (local demo)

Sign in at `/owner`, open **Orders**, and use **Add product**. Enter a name,
price and stock, optionally enter a SKU, and select a product picture and/or
video. Accepted pictures are JPEG, PNG and WebP (up to 5 MiB); accepted videos
are MP4 and WebM (up to 25 MiB). Product media is optional. The owner sees the
saved product's automatically generated ID and can attach or replace its media
later from the same product list.

The server generates a 32-character product ID. SQLite enforces uniqueness,
and IDs are reserved in the same database so a deleted product's ID cannot be
reused there. Leaving the SKU blank also generates a unique SKU; manually
entered SKUs must be unique. Existing products keep their original IDs and
SKUs. Product IDs are separate from the shorter order IDs.

The customer storefront at `/` shows active products with their picture
and video, if supplied. Only the signed-in owner can upload media. Media
serving is limited to active products in the local demo; it is not a public
hosting or production checkout setup. Media is saved in `product-media/` next
to the configured SQLite database. Keep that directory **and** the SQLite
database together when backing up or moving the project.

Creating the product and uploading its files are separate operations. If an
upload fails after a product is created, the product and its ID still exist.
Use the media controls on that existing product to retry; do not create the
product again. Do not expose the FastAPI owner API through the public
WhatsApp webhook tunnel.

## Check in the browser

1. Open `/owner` and add a product without specifying a SKU. Select a small
   picture and video. Confirm that the product list displays the generated ID
   and SKU and the saved media.
2. Refresh `/` and confirm that the same product shows its picture and video.
3. Try the same manual SKU for another product; the server must reject the
   duplicate. Try an invalid file or a file over the limit; the upload must
   fail without replacing the existing picture or video.
