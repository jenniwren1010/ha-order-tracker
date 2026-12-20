# Home Assistant Local Order Tracker (`order_tracker`)

A self-hosted, **read-only** Home Assistant 2026.x custom integration and zero-dependency Lovelace dashboard card that tracks your UK online shopping orders from confirmation through delivery.

- Connects privately via **IMAP4_SSL** (strictly `readonly=True` — never deletes, moves, or marks emails as read).
- Built for the **UK** (`DD/MM/YYYY`, GBP context, **Royal Mail, Evri, DPD, Yodel, DHL, UPS, FedEx, InPost, Amazon UK, eBay UK, Etsy, Shopify**).
- Uses a **three-tier extraction engine**:
  1. **Schema.org JSON-LD / Microdata** (structured order emails).
  2. **UK retailer & courier rules** (built-in regexes, date parsing, DPD/courier time slots, auto tracking links).
  3. **Optional AI fallback** (**Google Gemini API** or **local Ollama**, disabled by default until you turn it on in Options).
- Deduplicates and merges updates (*Ordered → Dispatched → In Transit → Out for Delivery → Delivered*) into one tidy entry per parcel.
- **Search, sort & filter controls** right on the dashboard card (instant search across nicknames, shops, items, and email snippets; filter by **Status**, **Company**, and **Due Date**; sort by due date, company, status stage, or recently updated).
- **Order Details & Full Email History:** click any order to inspect every linked email's sender, subject, date, readable snippet, and extracted **£ order total**, set a **friendly nickname**, **merge** duplicates into an existing order, or **dismiss** false positives as *"Not an order"* (with optional sender ignore).
- **Mystery Courier Detective:** hunts harder for hidden sender clues inside Royal Mail / Evri / DPD emails, tags unlinked courier-only parcels with a **Mystery parcel** badge, and highlights **★ Possible Matches** inside **Details** for one-click **Link & Merge**.
- **Archived History tab & mandatory receipt confirmation:** courier "Delivered" emails never archive automatically — you tick **Received** first, and archived orders stay browsable in the **Archived** tab (with one-click **Unarchive**).

---

## 1. Set Up Automatic Gmail Labeling (One-Time, ~1 Minute)

You never need to sort emails by hand. Pick either option:

### Option A (Recommended): Automatic `Orders` Label
**Quick 2-click import:**
1. Open **Gmail** on desktop → click the **gear icon** → **See all settings**.
2. Go to **Filters and Blocked Addresses** → **Import filters**.
3. Choose [`gmail-orders-filter.xml`](gmail-orders-filter.xml) from this repository → click **Open file** → **Create filters**.
4. Gmail will now automatically tag incoming order and courier emails with the **Orders** label behind the scenes.

**Or paste the filter manually:**
1. In Gmail's search bar, paste:
   ```text
   ("order confirmation" OR "your order" OR "thank you for your order" OR "order dispatched" OR "has been dispatched" OR "out for delivery" OR "due today" OR "has been delivered" OR "tracking number" OR "parcel number" OR from:(amazon.co.uk OR ebay.co.uk OR royalmail.com OR evri.com OR dpd.co.uk OR yodel.co.uk OR dhl.com OR ups.com OR fedex.com OR inpost.co.uk)) -unsubscribe -subject:(newsletter OR "flash sale" OR "% off")
   ```
2. Click the **sliders icon** on the right side of the search bar → **Create filter**.
3. Tick **Apply the label** → **New label** → enter `Orders` → tick **Never send it to Spam** → click **Create filter**.

*(Tip: Also tick **Also apply filter to matching conversations** to label your recent past orders straight away.)*

### Option B: Zero Gmail Setup (`INBOX`)
Prefer not to create a filter? During Home Assistant setup (Step 3), simply change the folder name from `Orders` to `INBOX`. The integration scans read-only and ignores normal emails and marketing newsletters automatically.

---

## 2. Create a Google App Password for IMAP

Home Assistant should **not** use your normal Gmail password. Create a dedicated 16-character App Password:

1. Visit [myaccount.google.com/security](https://myaccount.google.com/security).
2. Make sure **2-Step Verification** is turned **On**.
3. Search for **App passwords** (or go to [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords)).
4. Name it `Home Assistant Order Tracker` and click **Create**.
5. Copy the **16-character password** (ignore spaces when pasting).
6. In Gmail settings → **Forwarding and POP/IMAP**, verify **IMAP** is enabled.

---

## 3. Install in Home Assistant

### Manual Installation
1. Copy the `custom_components/order_tracker/` folder into your Home Assistant `/config/custom_components/` directory so you have:
   ```text
   /config/custom_components/order_tracker/
   ```
2. **Restart Home Assistant**.
3. Go to **Settings → Devices & services → Add integration**.
4. Search for **Order Tracker** and enter:
   - **IMAP host**: `imap.gmail.com`
   - **IMAP port**: `993`
   - **Email address**: your Gmail address
   - **Password / App Password**: the 16-character App Password from Step 2
   - **IMAP folder / Gmail label**: `Orders` (or `INBOX` if skipping the Gmail filter)
5. Click **Submit**. Home Assistant validates the connection and opens the folder in read-only mode.

### HACS Compatibility
This repository includes `hacs.json`. You can add it as a custom repository in HACS under the **Integration** category.

---

## 4. Enable Optional AI Fallback (Google Gemini or Local Ollama)

The AI helper starts **Off** (`none`) so built-in rules run immediately. To let **Google Gemini** sort and extract unusual retailer emails that rules cannot parse:

1. Go to [aistudio.google.com/apikey](https://aistudio.google.com/apikey) and create a **Gemini API key**.
2. In Home Assistant, go to **Settings → Devices & services → Order Tracker → Configure**.
3. Set:
   - **AI fallback parser**: `gemini`
   - **AI model name**: `gemini-2.5-flash` *(default if left blank)*
   - **AI API key**: paste your Gemini API key
4. Click **Submit**.

*(To use a local **Ollama** server instead, set **AI fallback parser** to `ollama`, **AI endpoint URL** to `http://<your-ollama-host>:11434/api/generate`, and **AI model name** to e.g. `llama3.2`.)*

> **Privacy note:** When using the `Orders` label, Gemini only ever receives emails that matched your order filter and could not be confidently parsed by the built-in rules — never your personal emails. Promotional emails return `is_order: false` and are ignored.

### Other Options
In the same **Configure** screen you can adjust:
- **Scan interval** (minutes, default `30`)
- **Email lookback window** (days, default `90`)
- **Auto-archive confirmed orders after** (days, default `3` — only applies **after** you tick **Received**)
- **Ignored senders** (comma-separated domains or email addresses)
- **Custom keyword rules** (one per line: `sender|subject|retailer|status`, e.g. `localbakery.co.uk|bread box|Local Bakery|dispatched`)

---

## 5. Add the Dashboard Card

The integration automatically serves and registers the bundled card at `/order_tracker/order-tracker-card.js`.

### Summary Card (Next 3 Expected + Click-Through Pop-Up)
For a compact dashboard (like an office dashboard), add the **Order Tracker Summary Card**. It displays the **next 3 items expected to arrive** and opens the **full Order Tracker screen in a pop-up modal** when clicked (no `browser_mod` or extra add-ons needed):

1. Open your dashboard (e.g. **Office Dashboard**) → **Edit Dashboard** → **Add card**.
2. Search for **Order Tracker Summary Card**, or add in YAML:
   ```yaml
   type: custom:order-tracker-summary-card
   title: Orders
   entity: sensor.order_tracker_active
   max_items: 3
   ```

*(Optional: set `navigation_path: /your-dashboard/orders` if you'd rather jump to a separate dashboard view instead of opening the pop-up.)*

### Full Order Tracker Card
1. Open any Lovelace dashboard → click the **pencil icon** (Edit Dashboard).
2. Click **Add card** → search for **Order Tracker Card**.
3. Or add manually in YAML:
   ```yaml
   type: custom:order-tracker-card
   title: Orders
   entity: sensor.order_tracker_active
   compact: false
   ```

**Manual resource fallback (if the card doesn't appear automatically):**
Go to **Settings → Dashboards → Resources → Add resource**:
- **URL**: `/order_tracker/order-tracker-card.js`
- **Resource type**: `JavaScript Module`

---

## 6. Sensors, Services & Phone Notification Automation

### Sensors Created
- `sensor.order_tracker_active` — count of active orders (attributes: `orders`, `last_scan`, `last_error`, `counts_by_status`)
- `sensor.order_tracker_arriving_today` — count due today or out for delivery (attribute: `orders`)
- `sensor.order_tracker_delivered_recent` — count delivered and not yet archived (attribute: `orders`)
- `sensor.order_tracker_archived` — count of archived orders for history & receipt lookup (attribute: `orders`)

### Services (Actions)
- `order_tracker.scan_now` *(supports `force_rescan`, `enrich_missing_items`, and `backfill_history`)*
- `order_tracker.add_order`
- `order_tracker.update_order` *(supports `nickname`, `order_total`, `status`, `items_summary`, `expected_delivery_date`)*
- `order_tracker.confirm_received` *(required before an order can be archived; accepts optional `archive_immediately: true`)*
- `order_tracker.confirm_and_archive_bulk`
- `order_tracker.mark_delivered` *(marks delivered and confirms receipt)*
- `order_tracker.archive_order` *(only archives orders where receipt is confirmed)*
- `order_tracker.unarchive_order` *(restores an archived order)*
- `order_tracker.merge_orders` *(merges a duplicate order + email history into an existing order)*
- `order_tracker.dismiss_order` *(dismisses a non-order permanently, optionally ignoring its sender)*
- `order_tracker.clear_delivered` *(only archives delivered orders where receipt is confirmed)*

### Example Phone Push Notification Automation
Whenever an order changes status, Home Assistant fires the `order_tracker_status_changed` event:

```yaml
alias: Parcel Delivery Notification
trigger:
  - platform: event
    event_type: order_tracker_status_changed
condition:
  - condition: template
    value_template: >
      {{ trigger.event.data.new_status in ['dispatched', 'out_for_delivery', 'delivered', 'delayed'] }}
action:
  - service: notify.mobile_app_your_phone
    data:
      title: "{{ trigger.event.data.retailer }} — {{ trigger.event.data.new_status | replace('_', ' ') | title }}"
      message: >
        {{ trigger.event.data.items_summary }}
        {% if trigger.event.data.carrier %} via {{ trigger.event.data.carrier }}{% endif %}
        {% if trigger.event.data.expected_delivery_date %} (ETA: {{ trigger.event.data.expected_delivery_date }}){% endif %}
      data:
        url: "{{ trigger.event.data.tracking_url or '' }}"
```

---

## 7. Local Development & Testing

```bash
# Run unit tests
python -m venv .venv
.venv\Scripts\pip install pytest
.venv\Scripts\pytest -v

# Preview the Lovelace card in your browser
python -m http.server 8765
# Open http://127.0.0.1:8765/preview/index.html
```
