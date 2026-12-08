"""Constants for the LibreEcho companion integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "libreecho"

# ESPHome builds the HA device from the satellite's project name
# "libreecho.satellite": manufacturer "libreecho", model "satellite".
ECHO_MANUFACTURER: Final = "libreecho"

# Object ids of the entities and actions the Echo offers over ESPHome
# (LibreEcho-UI src/adapter/esphomed.c).
ROOM_OBJECT_ID: Final = "room"
# The Echo's writable "Device name" text (firmware key 242).
DEVICE_NAME_OBJECT_ID: Final = "device_name"
ROOM_EQ_SWITCH_OBJECT_ID: Final = "room_eq"
ROOM_EQ_FILTERS_OBJECT_ID: Final = "room_eq_filters"
# The Echo's volumes (0-100). The sweep is a reply-class sound, so it plays at
# the reply volume, which follows the master volume unless set on its own.
VOLUME_OBJECT_ID: Final = "volume"
REPLY_VOLUME_OBJECT_ID: Final = "reply_volume"
ACTION_SET_ROOM_EQ: Final = "set_room_eq"
ACTION_ROOM_EQ_SWEEP: Final = "room_eq_sweep"
ACTION_ROOM_IDENT: Final = "room_ident"
ROOM_IDENT_SLOTS_MAX: Final = 8

# The Echo stores the room as at most 48 bytes on one line, without quotes or
# backslashes (PUT /api/v1/device).
ROOM_MAX_BYTES: Final = 48

# Room EQ limits and calibration sweep, from LibreEcho-UI src/room_eq.h. The
# sweep is the contract between the Echo's audiod and the page's analysis.
ROOM_EQ_MAX_FILTERS: Final = 8
ROOM_EQ_FREQ_RANGE: Final = (20.0, 20000.0)
ROOM_EQ_Q_RANGE: Final = (0.3, 16.0)
ROOM_EQ_GAIN_RANGE: Final = (-15.0, 6.0)
ROOM_EQ_SWEEP: Final = {
    "playing": False,
    "start_hz": 20,
    "end_hz": 16000,
    "sweep_ms": 3000,
    "gap_ms": 700,
    "lead_ms": 1000,
    "fade_ms": 20,
    "level_dbfs": -12,
    "sample_rate": 48000,
    "repeats_default": 10,
    "repeats_max": 16,
}

# One sidebar entry, "LibreEcho", with a tab per page.
PANEL_URL_PATH: Final = "libreecho"
PANEL_COMPONENT: Final = "libreecho-panel"
STATIC_URL: Final = "/libreecho_static"

# Options: the engines voice ID wraps.
CONF_STT_ENTITY: Final = "stt_entity_id"
CONF_AGENT: Final = "agent_id"
# The text-to-speech engine the "Names said right" engine wraps (pronounce.py).
CONF_TTS_ENTITY: Final = "tts_entity_id"

ISSUE_CHOOSE_ROOM: Final = "choose_room"
ISSUE_UNKNOWN_ROOM: Final = "unknown_room"
ISSUE_OLD_FIRMWARE: Final = "old_firmware"

# Music follows you: one sub-entry per person, naming the sensor that says
# which room they are in (e.g. Bermuda's area sensor for their phone).
SUBENTRY_MUSIC_FOLLOW: Final = "music_follow"
CONF_LOCATION_ENTITY: Final = "location_entity_id"
# Echo intercom (LibreEcho-UI src/adapter/intercom.h): actions and the call
# state text sensor ("idle", "calling", "connected"); DND from UI PR #31.
ACTION_INTERCOM_START: Final = "intercom_start"
ACTION_INTERCOM_END: Final = "intercom_end"
CALL_STATE_OBJECT_ID: Final = "intercom"
DND_OBJECT_ID: Final = "do_not_disturb"

# Model roles (models.py): research and background work.
CONF_RESEARCH_MODEL: Final = "research_model"
CONF_ADMIN_AGENT: Final = "admin_agent_id"
CONF_BACKGROUND_MODEL: Final = "background_model"
# An AI Task entity that can see pictures (camera snapshots).
CONF_VISION_MODEL: Final = "vision_model"
# Calendars whose events become household notifications (the calendar plugin).
CONF_HOUSEHOLD_CALENDARS: Final = "household_calendars"
# The LibreEcho Browser add-on's API (builtin/browser.py): found through
# Supervisor discovery, or set by hand in the options.
CONF_BROWSER_URL: Final = "browser_url"
CONF_BROWSER_TOKEN: Final = "browser_token"
# A microWakeWord trainer (wake_trainer.py) whose new versions of a word are
# installed on the Echos; the word defaults to the trainer's auto-train word.
CONF_WAKE_TRAINER_URL: Final = "wake_trainer_url"
CONF_WAKE_TRAINER_WORD: Final = "wake_trainer_word"
