import json

import pytest

from app.agy_client import AgyClient
from app.models import AgyError, MovedItemEvent


@pytest.mark.asyncio
async def test_classify_items_invokes_agy_with_verified_flags_and_parses_structured_output():
    captured_cmd = []

    async def fake_runner(cmd, timeout):
        captured_cmd.extend(cmd)
        envelope = {
            "status": "SUCCESS",
            "structured_output": {
                "assignments": [
                    {"item": "hafermilch", "department": "Kühlregal"},
                    {"item": "äpfel", "department": "Obst & Gemüse"},
                ]
            },
        }
        return 0, json.dumps(envelope), ""

    client = AgyClient(agy_bin="/usr/local/bin/agy", timeout_seconds=45, effort="low", model="flash", runner=fake_runner)
    result = await client.classify_items(["hafermilch", "äpfel"], ["Obst & Gemüse", "Kühlregal", "Sonstiges"])

    assert result == {"hafermilch": "Kühlregal", "äpfel": "Obst & Gemüse"}
    assert captured_cmd[:2] == ["/usr/local/bin/agy", "-p"]
    assert "--output-format" in captured_cmd and "json" in captured_cmd
    assert "--json-schema" in captured_cmd
    assert "--disable-slash-commands" in captured_cmd
    assert "--no-server" in captured_cmd
    assert "--print-timeout" in captured_cmd and "45s" in captured_cmd
    assert "--effort" in captured_cmd and "low" in captured_cmd
    assert "--model" in captured_cmd and "flash" in captured_cmd


@pytest.mark.asyncio
async def test_learn_department_order_returns_reordered_list():
    async def fake_runner(cmd, timeout):
        envelope = {
            "status": "SUCCESS",
            "structured_output": {"departments": ["Backwaren", "Obst & Gemüse", "Sonstiges"]},
        }
        return 0, json.dumps(envelope), ""

    client = AgyClient(runner=fake_runner)
    events = [
        MovedItemEvent(
            checklist_name="Einkauf",
            item_name="Brötchen",
            item_department="Backwaren",
            before_item=None,
            before_department=None,
            after_item="Äpfel",
            after_department="Obst & Gemüse",
        )
    ]
    updated = await client.learn_department_order("Rewe", ["Obst & Gemüse", "Backwaren", "Sonstiges"], events)
    assert updated == ["Backwaren", "Obst & Gemüse", "Sonstiges"]


@pytest.mark.asyncio
async def test_agy_errors_on_nonzero_exit_timeout_or_malformed_json():
    async def fail_exit(cmd, timeout):
        return 1, "", "auth expired"

    async def bad_json(cmd, timeout):
        return 0, "not-json", ""

    async def fail_status(cmd, timeout):
        return 0, json.dumps({"status": "ERROR", "response": "boom"}), ""

    for runner in (fail_exit, bad_json, fail_status):
        client = AgyClient(runner=runner)
        with pytest.raises(AgyError):
            await client.classify_items(["milch"], ["Kühlregal", "Sonstiges"])


@pytest.mark.asyncio
async def test_classify_items_empty_list_does_not_invoke_runner():
    called = False

    async def fake_runner(cmd, timeout):
        nonlocal called
        called = True
        return 0, "{}", ""

    client = AgyClient(runner=fake_runner)
    result = await client.classify_items([], ["Obst & Gemüse", "Sonstiges"])

    assert result == {}
    assert called is False


@pytest.mark.asyncio
async def test_parses_response_json_fallback_when_structured_output_missing():
    captured_cmd = []

    async def fake_runner(cmd, timeout):
        captured_cmd.extend(cmd)
        envelope = {
            "status": "SUCCESS",
            "response": json.dumps(
                {
                    "assignments": [
                        {"item": "milch", "department": "Kühlregal"},
                    ]
                }
            ),
        }
        return 0, json.dumps(envelope), ""

    client = AgyClient(effort="", model=None, runner=fake_runner)
    result = await client.classify_items(["milch"], ["Kühlregal", "Sonstiges"])

    assert result == {"milch": "Kühlregal"}
    assert "--effort" not in captured_cmd
    assert "--model" not in captured_cmd


@pytest.mark.asyncio
async def test_default_runner_converts_missing_binary_into_agy_error():
    client = AgyClient(agy_bin="/nonexistent/agy-binary-for-test", timeout_seconds=1)
    with pytest.raises(AgyError):
        await client.classify_items(["milch"], ["Kühlregal", "Sonstiges"])


@pytest.mark.asyncio
async def test_invalid_structured_output_raises_agy_error():
    async def missing_payload(cmd, timeout):
        return 0, json.dumps({"status": "SUCCESS", "response": "not-json"}), ""

    async def wrong_classify_shape(cmd, timeout):
        return 0, json.dumps({"status": "SUCCESS", "structured_output": {"assignments": "bad"}}), ""

    async def wrong_learn_shape(cmd, timeout):
        return 0, json.dumps({"status": "SUCCESS", "structured_output": {"departments": "bad"}}), ""

    for runner in (missing_payload, wrong_classify_shape):
        client = AgyClient(runner=runner)
        with pytest.raises(AgyError):
            await client.classify_items(["milch"], ["Kühlregal", "Sonstiges"])

    client = AgyClient(runner=wrong_learn_shape)
    with pytest.raises(AgyError):
        await client.learn_department_order("Rewe", ["Obst & Gemüse", "Sonstiges"], [])


@pytest.mark.asyncio
async def test_default_runner_timeout_raises_agy_error(monkeypatch):
    import asyncio

    class FakeProcess:
        def __init__(self):
            self.killed = False

        async def communicate(self):
            await asyncio.sleep(5)
            return b"", b""

        def kill(self):
            self.killed = True

        async def wait(self):
            return -9

    fake_proc = FakeProcess()

    async def fake_create_subprocess_exec(*cmd, **kwargs):
        return fake_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    client = AgyClient(timeout_seconds=-10)
    with pytest.raises(AgyError, match="timed out"):
        await client.classify_items(["milch"], ["Kühlregal", "Sonstiges"])
    assert fake_proc.killed is True
