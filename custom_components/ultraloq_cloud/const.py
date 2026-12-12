"""Constants for the ULTRALOQ Cloud integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "ultraloq_cloud"
MANUFACTURER: Final = "U-tec"

API_BASE: Final = "https://air.ultraloq.com/api/"
WS_URL: Final = "wss://air.ultraloq.com/ws/"

EVENT_ACTIVITY: Final = "ultraloq_cloud_activity"

CONF_EMAIL: Final = "email"
CONF_PASSWORD: Final = "password"
CONF_TOKEN: Final = "token"
CONF_TOKEN_EXP: Final = "token_exp"
CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_AUTO_LINK: Final = "auto_link"
CONF_LOCK_OVERRIDES: Final = "lock_overrides"
CONF_CREATE_CLOUD_LOCKS: Final = "create_cloud_locks"
CONF_MATTER_CHANGED_BY: Final = "matter_changed_by"
ATTR_ACTIVITY_ENTITY_ID: Final = "activity_entity_id"

COMMAND_DEBOUNCE_SECONDS: Final = 60
COMMAND_CONFIRM_ATTEMPTS: Final = 3
COMMAND_CONFIRM_DELAY: Final = 2.0
COMMAND_PENDING_SECONDS: Final = 180

# Matter's changed_by is only overwritten when its state already matches the
# cloud row and the two timestamps are this close.
CHANGED_BY_WINDOW: Final = 300

DEFAULT_SCAN_INTERVAL: Final = 60
MIN_SCAN_INTERVAL: Final = 30
MAX_SCAN_INTERVAL: Final = 600

# Space cloud calls out. The capture did not publish a rate limit.
DEFAULT_MIN_INTERVAL: Final = 0.3
REQUEST_TIMEOUT: Final = 30

# Re-login before the 7-day JWT expires. There is no refresh endpoint.
TOKEN_REFRESH_MARGIN: Final = 3600
TOKEN_LIFETIME: Final = 604800

ACTIVITY_PAGE_LIMIT: Final = 30
ACTIVITY_MAX_PAGES: Final = 5
SEEN_ID_LIMIT: Final = 2000
STORAGE_VERSION: Final = 1

TOKEN_ERROR_CODES: Final = frozenset({101, 502, 20011, 21022})
SUCCESS_CODES: Final = frozenset({0, 200})

USER_TYPE_NORMAL: Final = 0
USER_TYPE_TEMPORARY: Final = 2
USER_TYPE_ADMIN: Final = 3

USER_TYPE_NAMES: Final = {
    USER_TYPE_NORMAL: "normal",
    USER_TYPE_TEMPORARY: "temporary",
    USER_TYPE_ADMIN: "admin",
}

BATTERY_LABELS: Final = {3: "high", 2: "medium", 1: "low", 0: "alert", -1: "halt"}
BATTERY_OPTIONS: Final = ["high", "medium", "low", "alert", "halt", "unknown"]

# -1/-2 are documented inconsistently (formatter vs lock-detail page).
LOCK_STATE_LABELS: Final = {
    1: "unlocked",
    2: "locked",
    3: "jammed",
    -1: "transitional",
    -2: "transitional",
}
WORK_MODE_LABELS: Final = {0: "normal", 1: "passage", 2: "lockout", -1: "changing"}
DOOR_LABELS: Final = {1: "closed", 0: "open", -1: "unpaired", -2: "no_sensor"}

# access_type values from the Air bundle. 138 and 139 are both described as HomeKit.
ACCESS_METHODS: Final = {
    6: "auto",
    7: "manual",
    128: "pin",
    129: "fingerprint",
    130: "card",
    131: "app",
    132: "alexa",
    133: "google",
    134: "ifttt",
    135: "smartthings",
    136: "api",
    138: "homekit",
    139: "homekit",
}

ERROR_MESSAGES: Final = {
    101: "Token verification failed. Log in again.",
    502: "Token verification failed. Log in again.",
    10002: "ULTRALOQ could not find that user or lock.",
    10005: "ULTRALOQ blocked the request with a security check.",
    20001: "Missing required field.",
    20002: "Attempt unsuccessful.",
    20011: "Please log in again.",
    20021: "Verification code error.",
    21001: "Email is missing.",
    21002: "Email format is invalid.",
    21003: "Email already exists.",
    21004: "Email does not exist.",
    21011: "Password is missing.",
    21012: "Password format is invalid.",
    21013: "Password does not match.",
    21014: "Password verification failed.",
    21021: "Account is disabled.",
    21022: "Please log in again.",
    21023: "Account is not activated.",
    21031: "Phone number is empty.",
    21033: "Phone number already exists.",
    21034: "Phone number is not registered.",
    62001: "Account is not activated.",
    66001: "That email is already used by a user.",
    66002: "User does not exist.",
    66003: "That PIN is already used by another user.",
    66004: "ULTRALOQ rejected the format.",
    66005: "That lock already has the maximum number of users.",
    66006: "That key card is already used.",
}

CREDENTIAL_ERROR_CODES: Final = frozenset(
    {21001, 21002, 21004, 21011, 21012, 21013, 21014}
)

CLOUD_ACCEPT_NOTE: Final = (
    "The ULTRALOQ cloud accepted the change. A code 200 response means the "
    "cloud queued it; the lock applies user and PIN changes later, and an "
    "offline lock may not have them yet."
)
DISABLE_USER_WARNING: Final = (
    "Disabling a user removes that person's access on every lock. Enabling "
    "the user again does not restore the old access; grant each lock again."
)

WEEKDAY_NAMES: Final = {
    "sunday": 0,
    "sun": 0,
    "monday": 1,
    "mon": 1,
    "tuesday": 2,
    "tue": 2,
    "tues": 2,
    "wednesday": 3,
    "wed": 3,
    "thursday": 4,
    "thu": 4,
    "thur": 4,
    "thurs": 4,
    "friday": 5,
    "fri": 5,
    "saturday": 6,
    "sat": 6,
}
