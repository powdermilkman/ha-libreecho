# Writing a LibreEcho plugin

Plugin API version 1, **experimental**: things may still change until LibreEcho's own
built-in plugins (audiobooks, calendar, cameras, expert, memory, browser) have used it for a while.

A plugin is an ordinary Home Assistant custom integration that depends on `libreecho`
and has a `libreecho.py` file. Install it through HACS like any integration; give it its
own config flow for anything global (server addresses, tokens).

```json
// manifest.json
{ "domain": "my_plugin", "name": "My plugin", "dependencies": ["libreecho"], "version": "1.0.0" }
```

```python
# libreecho.py
import voluptuous as vol
from custom_components.libreecho.plugins import (
    ContextLine, LibreEchoPlugin, PersonField, PluginTool,
)

class Greet(PluginTool):
    name = "greet"
    description = "Greets the person speaking by their favourite nickname."
    parameters = vol.Schema({})

    async def async_run(self, turn, args, llm_context):
        if turn is None or not turn.household:
            return {"error": "I don't know who you are"}
        nick = self.plugin.api.person_setting(turn.person.id, "nickname")
        return {"say": f"Hello {nick or turn.person.name}"}

class MyPlugin(LibreEchoPlugin):
    key = "my_plugin"
    name = "My plugin"
    version = "1.0.0"

    def tools(self, turn):
        return [Greet(self)]

    async def async_context(self, turn):
        return [ContextLine("The house has a cat called Miso.", priority=80)]

    def person_fields(self):
        return [PersonField("nickname", "Nickname")]

async def async_get_plugin(hass):
    return MyPlugin()
```

A tool's `async_run` may return a plain dict, as above, or a Home Assistant `ToolResult`
(`from custom_components.libreecho.plugins import ToolResult`). LibreEcho hands Home
Assistant a `ToolResult` either way (returning bare dicts from tools is deprecated in
Home Assistant and stops working in 2027.11), and marks a dict with an `"error"` key as
a failed call so the model is told. Return `ToolResult(data=..., error=...)` yourself to
choose differently.

## What a plugin gets

- **`turn`** (for tools, context and after-turn work): `device_id`, `area_id`, `text`,
  `person`, `confidence` (`known`, `probably`, `unknown`, `guest`), `follow_up`,
  `claimed`, and the helpers `turn.personal` (known household member: personal items are
  fine) and `turn.household` (known or probably).
- **`self.api`** (`LibreEchoAPI`, set in `async_setup`):
  - `api.people`: everyone, `find(name)`, `current(device_id)`, `nearest_device(person_id)`,
    `last_heard`.
  - `api.person_setting(person_id, field)`, `api.people_with(field)`.
  - `api.device(device_id)`, `api.targets(device_ids=, area_ids=, person_id=)`: device
    adapters, each with `capabilities` (`speak`, `sound`, `sound_url`, `glow`,
    `sleep_timer`, `whisper`).
  - `api.async_say`, `api.async_play_sound`, `api.async_glow`, `api.async_clear_glow`:
    respect do not disturb (clearing excepted) and check inputs, on Echos and other
    Assist satellites alike.
  - `api.async_sleep_timer(targets, minutes, fade_seconds=120)`,
    `api.async_cancel_sleep_timer(targets)`: on the Echo where its firmware can (smooth
    fade, dimming ring), otherwise in Home Assistant on the device's or its area's player.
  - `api.async_ask_model(role, prompt, instructions=, structure=, attachments=)` with role
    `voice`, `research`, `background` or `vision`. Attachments (AI Task models only) are
    `{"media_content_id": "media-source://camera/camera.x", "media_content_type": "image/jpeg"}`.

## Rules

- Tools are offered as `libreecho__<key>_<name>`. Return no tools you don't want a guest
  or an unknown speaker to use.
- Context must be quick (0.5 s) and short: all plugins share about 1500 characters, and
  lower `priority` numbers are kept first.
- `async_after_turn` runs after the reply, in the background.
- Never treat voice ID as proof of identity: never unlock, disarm or buy anything on it.
- Secrets go in your own config entry, never in person settings.
- `panel()` can return a `PanelTab` to add a tab to the LibreEcho sidebar entry.
