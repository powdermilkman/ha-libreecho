"""Expert: the quick voice model hands a hard question to a stronger one.

The voice model answers every spoken request; it is picked for speed. When a
question needs real thinking (working something out step by step, sums,
planning, comparing options, explaining something tricky, advice with
trade-offs) it can call ``ask`` with the question and what it knows that
matters. The **research** model role answers (Configure; any conversation
agent or AI Task entity), and the voice model says the answer in its own
words.

- Spoken requests can't wait long, so ``ask`` waits up to ``WAIT_SECONDS``.
  A slower answer keeps going in the background and arrives as an inbox
  notification on the device it was asked on: the ring glows, and the Action
  button or "read my messages" reads it (household only, like browser
  research; anyone else is told it took too long).
- No tool while the research model is the same as the voice model, or isn't
  set (nothing stronger to ask), or while the expert itself is answering, so
  it can never ask itself.
- The expert runs as no one: it thinks, it doesn't change the home. The
  speaker-aware assistant's admin rules are untouched.
- Works through the Assist API, so any voice hardware and any conversation
  agent can use it. Turn it off on the Plugins tab.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
import logging
import re
from typing import Any

import voluptuous as vol

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .. import models
from ..const import DOMAIN
from ..plugins import ContextLine, LibreEchoPlugin, PluginTool
from ..reminders import MESSAGE_MAX

_LOGGER = logging.getLogger(__name__)

WAIT_SECONDS = 20  # a spoken request waits this long
WAIT_NO_DEVICE = 90  # typed in Home Assistant: nobody is standing at a speaker
BACKGROUND_SECONDS = 300
QUESTION_MAX = 1000
NOTES_MAX = 2000

# Set while the expert answers, so its own tools can't include ``ask``.
_ANSWERING: ContextVar[bool] = ContextVar("libreecho_expert_answering", default=False)

INSTRUCTIONS = (
    "A household voice assistant is passing you a question it found hard. Work it out "
    "properly: do the full calculation or reasoning step by step and check it; never "
    "estimate a figure you can calculate. Then end with a line starting 'Answer:' that "
    "gives the result in one to three plain spoken sentences (no markdown, no lists, no "
    "links), with the exact figures from your working. If something important is "
    "missing, say what you'd need to know. Only answer; don't change anything in the "
    "home. It is {now}.{who}"
)
ANSWER_RE = re.compile(r"(?:^|\s)\**answer\**\s*:\**", re.IGNORECASE)
WORKING_MAX = 1500

CONTEXT = (
    "For questions that need careful thinking (working something out step by step, "
    "sums, planning, comparing options, tricky explanations, advice), use the expert ask "
    "tool and say its answer, rather than guessing. Answer simple questions and device "
    "requests yourself."
)


class Ask(PluginTool):
    name = "ask"
    description = (
        "Ask a stronger, slower model a question that needs careful thinking: working "
        "something out step by step, maths, planning, comparing options, explaining "
        "something tricky, advice with trade-offs. Not for controlling devices, simple "
        "facts or chit-chat. question: the full question in words that make sense on their "
        "own, with every number and detail the person gave, exactly as they said it. "
        "notes: anything else from the conversation it needs (earlier details, numbers, "
        "preferences). Say the answer you get back, keeping its figures exactly as given: "
        "don't round them differently or work them out again yourself; the working is "
        "there if they ask how. If it "
        "comes back pending, tell them you're still thinking and the answer will be "
        "waiting for them (the ring glows; the Action button or 'read my messages' reads it)."
    )
    parameters = vol.Schema(
        {
            vol.Required("question"): vol.All(str, vol.Length(min=3, max=QUESTION_MAX)),
            vol.Optional("notes"): vol.All(str, vol.Length(max=NOTES_MAX)),
        }
    )

    async def async_run(self, turn, args, llm_context) -> dict[str, Any]:
        plugin: ExpertPlugin = self.plugin  # type: ignore[assignment]
        return await plugin.async_ask(
            " ".join(args["question"].split()),
            str(args.get("notes") or "").strip(),
            turn,
            device_id=(turn.device_id if turn is not None else None) or llm_context.device_id,
        )


class ExpertPlugin(LibreEchoPlugin):
    key = "expert"
    name = "Expert"
    description = "Lets the voice model hand hard questions to the research model."
    version = "1.0"
    builtin = True

    async def async_setup(self, api) -> None:
        await super().async_setup(api)
        self._tasks: set[asyncio.Task] = set()

    async def async_unload(self) -> None:
        for task in list(self._tasks):
            task.cancel()

    @property
    def ready(self) -> bool:
        """A research model is set and isn't just the voice model again."""
        hass = self.api.hass
        expert = models.model_for(hass, models.RESEARCH)
        if not expert or expert == models.model_for(hass, models.VOICE):
            return False
        # Asking the speaker-aware assistant would only reach the voice model.
        entry = er.async_get(hass).async_get(expert)
        return entry is None or entry.platform != DOMAIN

    def tools(self, turn) -> list:
        if _ANSWERING.get() or not self.ready:
            return []
        return [Ask(self)]

    async def async_context(self, turn) -> list[ContextLine]:
        if _ANSWERING.get() or not self.ready:
            return []
        return [ContextLine(CONTEXT, priority=45)]

    # -- asking ----------------------------------------------------------------

    async def _answer(self, question: str, notes: str, who: str) -> str:
        token = _ANSWERING.set(True)
        try:
            prompt = f"Question: {question}"
            if notes:
                prompt += f"\n\nWhat the assistant knows: {notes}"
            now = dt_util.now().strftime("%A %-d %B %Y, %H:%M")
            text = await self.api.async_ask_model(
                models.RESEARCH,
                prompt,
                instructions=INSTRUCTIONS.format(now=now, who=who),
            )
        finally:
            _ANSWERING.reset(token)
        return str(text or "").strip()

    async def async_ask(
        self, question: str, notes: str, turn, *, device_id: str | None = None
    ) -> dict[str, Any]:
        who = ""
        if turn is not None and turn.personal and turn.person is not None:
            who = f" The person asking is {turn.person.call_name or turn.person.name}."
        job = asyncio.ensure_future(
            asyncio.wait_for(self._answer(question, notes, who), BACKGROUND_SECONDS)
        )
        wait = WAIT_SECONDS if device_id else WAIT_NO_DEVICE
        try:
            text = await asyncio.wait_for(asyncio.shield(job), wait)
        except TimeoutError:
            return self._later(question, job, turn, device_id)
        except HomeAssistantError as err:
            _LOGGER.warning("The expert couldn't answer %r: %s", question, err)
            return {"error": f"The stronger model couldn't answer: {err}"}
        answer, working = split_answer(text)
        if not answer:
            return {"error": "The stronger model gave no answer"}
        result = {"answer": answer}
        if working:
            result["working"] = working
        return result

    def _later(self, question: str, job: asyncio.Future, turn, device_id: str | None) -> dict:
        """Too slow to wait for: finish in the background, answer via the inbox."""
        if turn is None or not turn.household or not device_id:
            job.cancel()
            return {"error": "The stronger model took too long; answer as best you can"}
        person_id = turn.person.id if turn.personal and turn.person is not None else None

        async def deliver() -> None:
            try:
                text = split_answer(await job)[0]
            except Exception as err:  # noqa: BLE001 - reported through the inbox
                _LOGGER.warning("The expert couldn't answer %r: %s", question, err)
                text = f"I couldn't finish thinking about {question}."
            inbox = self.api.hass.data.get(DOMAIN, {}).get("inbox")
            if inbox is None:
                return
            inbox.notify(
                (text or f"I couldn't work out an answer about {question}.")[:MESSAGE_MAX],
                title=f"About {question[:80]}",
                person_id=person_id,
                device_ids=[device_id],
                source="expert",
            )

        task = self.api.hass.async_create_background_task(deliver(), "libreecho expert")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return {
            "pending": True,
            "answer": "still thinking; it will wait on this device and the ring glows when ready",
        }


def split_answer(text: str) -> tuple[str, str]:
    """(the answer to say, the end of the working before it).

    The expert ends with a line starting "Answer:". Without one, all of it
    is the answer.
    """
    text = (text or "").strip()
    marks = list(ANSWER_RE.finditer(text))
    if not marks:
        return " ".join(text.split()), ""
    last = marks[-1]
    answer = " ".join(text[last.end():].replace("*", "").split())
    working = " ".join(text[: last.start()].split())
    if not answer:
        return working, ""
    if len(working) > WORKING_MAX:
        working = "..." + working[-WORKING_MAX:]
    return answer, working
