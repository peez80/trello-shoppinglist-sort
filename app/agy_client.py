import asyncio
from collections.abc import Awaitable, Callable
import json
from typing import Any

from app.models import AgyError, MovedItemEvent

AgyRunner = Callable[[list[str], int], Awaitable[tuple[int, str, str]]]


async def _default_subprocess_runner(
    cmd: list[str],
    timeout: int,
) -> tuple[int, str, str]:
    """Execute agy CLI as a subprocess with a hard timeout beyond print-timeout."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise AgyError(f"agy binary not found at {cmd[0]!r}") from exc
    except OSError as exc:
        raise AgyError(f"Failed to start agy subprocess: {exc}") from exc

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(),
            timeout=timeout + 10,
        )
    except TimeoutError as exc:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        raise AgyError(f"agy subprocess timed out after {timeout + 10}s") from exc

    returncode = proc.returncode if proc.returncode is not None else -1
    return (
        returncode,
        stdout_bytes.decode("utf-8", errors="replace"),
        stderr_bytes.decode("utf-8", errors="replace"),
    )


def _parse_envelope(stdout: str) -> dict[str, Any]:
    """Parse and validate the JSON envelope emitted by `agy -p --output-format json`."""
    try:
        envelope = json.loads(stdout)
    except ValueError as exc:
        raise AgyError(f"agy returned malformed JSON: {exc}") from exc

    if not isinstance(envelope, dict):
        raise AgyError("agy JSON envelope must be an object.")

    status = envelope.get("status")
    if status != "SUCCESS":
        detail = envelope.get("error") or envelope.get("response") or ""
        suffix = f": {detail}" if detail else ""
        raise AgyError(f"agy reported non-success status {status!r}{suffix}")

    structured = envelope.get("structured_output")
    if structured is None:
        response = envelope.get("response")
        if isinstance(response, dict):
            structured = response
        elif isinstance(response, str) and response.strip():
            try:
                structured = json.loads(response)
            except ValueError as exc:
                raise AgyError(f"agy response fallback is not valid JSON: {exc}") from exc

    if not isinstance(structured, dict):
        raise AgyError("agy output is missing a valid structured_output object.")

    return structured


class AgyClient:
    """Async wrapper around the `agy -p` headless CLI for AI classification and route learning."""

    def __init__(
        self,
        agy_bin: str = "/usr/local/bin/agy",
        timeout_seconds: int = 60,
        effort: str | None = "low",
        model: str | None = None,
        runner: AgyRunner | None = None,
    ) -> None:
        self._agy_bin = agy_bin
        self._timeout_seconds = timeout_seconds
        self._effort = effort
        self._model = model
        self._runner: AgyRunner = runner or _default_subprocess_runner

    def _build_command(self, prompt: str, schema: dict[str, Any]) -> list[str]:
        """Build the verified `agy -p` CLI invocation with JSON schema flags."""
        cmd = [
            self._agy_bin,
            "-p",
            prompt,
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(schema, ensure_ascii=False),
            "--disable-slash-commands",
            "--no-server",
            "--print-timeout",
            f"{self._timeout_seconds}s",
        ]
        if self._effort:
            cmd.extend(["--effort", self._effort])
        if self._model:
            cmd.extend(["--model", self._model])
        return cmd

    async def _run_structured(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Invoke `agy -p`, verify exit status, and extract structured output."""
        cmd = self._build_command(prompt, schema)
        returncode, stdout, stderr = await self._runner(cmd, self._timeout_seconds)
        if returncode != 0:
            detail = stderr.strip() or stdout.strip()
            if len(detail) > 300:
                detail = f"{detail[:300]}..."
            suffix = f": {detail}" if detail else ""
            raise AgyError(f"agy exited with code {returncode}{suffix}")
        return _parse_envelope(stdout)

    async def classify_items(
        self,
        items: list[str],
        departments: list[str],
    ) -> dict[str, str]:
        """Classify normalized grocery items into one of the given supermarket departments."""
        if not items:
            return {}

        schema: dict[str, Any] = {
            "type": "object",
            "properties": {
                "assignments": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "item": {"type": "string"},
                            "department": {"type": "string", "enum": departments},
                        },
                        "required": ["item", "department"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["assignments"],
            "additionalProperties": False,
        }

        prompt = (
            "You are classifying German grocery shopping list items into supermarket departments.\n"
            f"Allowed departments: {json.dumps(departments, ensure_ascii=False)}\n"
            f"Items to classify: {json.dumps(items, ensure_ascii=False)}\n"
            "Assign each item string exactly as given to the single best matching department from the allowed list. "
            "Use 'Sonstiges' (if present in the allowed departments) when an item does not clearly fit elsewhere."
        )

        payload = await self._run_structured(prompt, schema)
        assignments = payload.get("assignments")
        if not isinstance(assignments, list):
            raise AgyError("agy classify_items output is missing an 'assignments' list.")

        result: dict[str, str] = {}
        for entry in assignments:
            if not isinstance(entry, dict):
                raise AgyError("agy classify_items assignment entry must be an object.")
            item = entry.get("item")
            department = entry.get("department")
            if not isinstance(item, str) or not isinstance(department, str):
                raise AgyError("agy classify_items assignment entry has invalid item or department type.")
            result[item] = department

        return result

    async def learn_department_order(
        self,
        market_name: str,
        current_departments: list[str],
        moved_events: list[MovedItemEvent],
    ) -> list[str]:
        """Suggest an updated department route order based on user manual reorder events."""
        schema: dict[str, Any] = {
            "type": "object",
            "properties": {
                "departments": {
                    "type": "array",
                    "items": {"type": "string"},
                }
            },
            "required": ["departments"],
            "additionalProperties": False,
        }

        serialized_events = [event.model_dump() for event in moved_events]
        prompt = (
            f"You are updating the walking route department order for supermarket '{market_name}'.\n"
            f"Current department order: {json.dumps(current_departments, ensure_ascii=False)}\n"
            f"Observed manual item moves in checklists: {json.dumps(serialized_events, ensure_ascii=False)}\n"
            "Reposition each moved item's department relative to its surrounding before/after neighbor departments "
            "so the order matches the user's actual walking route through the store. "
            "CRITICAL: Return EVERY department from Current department order exactly once, with identical spelling, "
            "no additions, no removals, and no duplicates."
        )

        payload = await self._run_structured(prompt, schema)
        departments = payload.get("departments")
        if not isinstance(departments, list) or not all(isinstance(dept, str) for dept in departments):
            raise AgyError("agy learn_department_order output is missing a valid 'departments' list.")

        return list(departments)
