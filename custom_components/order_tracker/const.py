"""Constants for the Home Assistant Order Tracker integration."""

from __future__ import annotations

DOMAIN = "order_tracker"
NAME = "Order Tracker"
VERSION = "1.3.0"

# Home Assistant storage
STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}.orders"
MAX_PROCESSED_IDS = 5000
MAX_LLM_CALLS_PER_SCAN = 10
MAX_LLM_RETRIES = 3
MAX_EMAIL_HISTORY_PER_ORDER = 20
MAX_EMAIL_SNIPPET_CHARS = 600

# Events
EVENT_STATUS_CHANGED = f"{DOMAIN}_status_changed"

# Frontend card static registration
CARD_URL = f"/{DOMAIN}/order-tracker-card.js"
CARD_STATIC_DIR = "frontend"

# Config entry keys
CONF_IMAP_HOST = "imap_host"
CONF_IMAP_PORT = "imap_port"
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_FOLDER = "folder"

# Options keys
CONF_SCAN_INTERVAL = "scan_interval"
CONF_LOOKBACK_DAYS = "lookback_days"
CONF_AUTO_ARCHIVE_DAYS = "auto_archive_days"
CONF_AI_MODE = "ai_mode"
CONF_AI_ENDPOINT = "ai_endpoint"
CONF_AI_MODEL = "ai_model"
CONF_AI_API_KEY = "ai_api_key"
CONF_IGNORED_SENDERS = "ignored_senders"
CONF_CUSTOM_RULES = "custom_rules"

# Defaults
DEFAULT_IMAP_HOST = "imap.gmail.com"
DEFAULT_IMAP_PORT = 993
DEFAULT_FOLDER = "Orders"
DEFAULT_SCAN_INTERVAL = 30  # minutes
DEFAULT_LOOKBACK_DAYS = 90
DEFAULT_AUTO_ARCHIVE_DAYS = 3
DEFAULT_AI_MODE = "none"
DEFAULT_OLLAMA_ENDPOINT = "http://localhost:11434/api/generate"
DEFAULT_OLLAMA_MODEL = "llama3.2"
DEFAULT_GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_GEMINI_MODEL = "gemini-flash-latest"
DEFAULT_IGNORED_SENDERS = ""
DEFAULT_CUSTOM_RULES = ""

# AI modes
AI_MODE_NONE = "none"
AI_MODE_OLLAMA = "ollama"
AI_MODE_GEMINI = "gemini"
AI_MODES = [AI_MODE_NONE, AI_MODE_OLLAMA, AI_MODE_GEMINI]

# Order statuses
STATUS_ORDERED = "ordered"
STATUS_DISPATCHED = "dispatched"
STATUS_IN_TRANSIT = "in_transit"
STATUS_OUT_FOR_DELIVERY = "out_for_delivery"
STATUS_DELIVERED = "delivered"
STATUS_DELAYED = "delayed"
STATUS_CANCELLED = "cancelled"

ALL_STATUSES = [
    STATUS_ORDERED,
    STATUS_DISPATCHED,
    STATUS_IN_TRANSIT,
    STATUS_OUT_FOR_DELIVERY,
    STATUS_DELIVERED,
    STATUS_DELAYED,
    STATUS_CANCELLED,
]

# Monotonic rank for progressive statuses
STATUS_RANK: dict[str, int] = {
    STATUS_ORDERED: 1,
    STATUS_DISPATCHED: 2,
    STATUS_IN_TRANSIT: 3,
    STATUS_OUT_FOR_DELIVERY: 4,
    STATUS_DELIVERED: 5,
}

# Statuses considered "exception" flags that can always be applied
EXCEPTION_STATUSES = {STATUS_DELAYED, STATUS_CANCELLED}

# Statuses representing an update that may match a recent active order without order_number
UPDATE_STATUSES = {
    STATUS_DISPATCHED,
    STATUS_IN_TRANSIT,
    STATUS_OUT_FOR_DELIVERY,
    STATUS_DELIVERED,
    STATUS_DELAYED,
    STATUS_CANCELLED,
}

# Carriers
CARRIER_ROYAL_MAIL = "Royal Mail"
CARRIER_EVRI = "Evri"
CARRIER_DPD = "DPD"
CARRIER_YODEL = "Yodel"
CARRIER_DHL = "DHL"
CARRIER_UPS = "UPS"
CARRIER_FEDEX = "FedEx"
CARRIER_INPOST = "InPost"
CARRIER_AMAZON = "Amazon Logistics"
CARRIER_OTHER = "Other"

KNOWN_CARRIERS = [
    CARRIER_ROYAL_MAIL,
    CARRIER_EVRI,
    CARRIER_DPD,
    CARRIER_YODEL,
    CARRIER_DHL,
    CARRIER_UPS,
    CARRIER_FEDEX,
    CARRIER_INPOST,
    CARRIER_AMAZON,
    CARRIER_OTHER,
]

# UK carrier tracking URL templates
CARRIER_TRACKING_URLS: dict[str, str] = {
    CARRIER_ROYAL_MAIL: "https://www.royalmail.com/track-your-item#/tracking-results/{tracking}",
    CARRIER_EVRI: "https://www.evri.com/track/parcel/{tracking}",
    CARRIER_DPD: "https://track.dpd.co.uk/search?reference={tracking}",
    CARRIER_YODEL: "https://www.yodel.co.uk/tracking/{tracking}",
    CARRIER_DHL: "https://www.dhl.com/gb-en/home/tracking/tracking-express.html?submit=1&tracking-id={tracking}",
    CARRIER_UPS: "https://www.ups.com/track?loc=en_GB&tracknum={tracking}",
    CARRIER_FEDEX: "https://www.fedex.com/fedextrack/?trknbr={tracking}",
    CARRIER_INPOST: "https://inpost.co.uk/track-and-trace/{tracking}",
}

# Service names
SERVICE_SCAN_NOW = "scan_now"
SERVICE_ADD_ORDER = "add_order"
SERVICE_UPDATE_ORDER = "update_order"
SERVICE_MARK_DELIVERED = "mark_delivered"
SERVICE_CONFIRM_RECEIVED = "confirm_received"
SERVICE_CONFIRM_AND_ARCHIVE_BULK = "confirm_and_archive_bulk"
SERVICE_ARCHIVE_ORDER = "archive_order"
SERVICE_UNARCHIVE_ORDER = "unarchive_order"
SERVICE_MERGE_ORDERS = "merge_orders"
SERVICE_DISMISS_ORDER = "dismiss_order"
SERVICE_CLEAR_DELIVERED = "clear_delivered"

# Matching window (days) for carrier/retailer updates without order_number
FALLBACK_MATCH_DAYS = 14

# Platforms
PLATFORMS = ["sensor"]
