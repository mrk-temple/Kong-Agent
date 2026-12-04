import asyncio
import time
from fastapi.testclient import TestClient
from kong.application.client import LocalClient
from kong.contracts import Act, Action, FinalResponse
from kong.local_api.app import create_app
from kong.models.fake import ScriptedModel


def test_http_save_request_requires_digest_and_has_real_idempotent_receipt(tmp_path):
    app = create_app(tmp_path, origin="http://127.0.0.1:8765", token="fixture",
        model_factory=lambda: ScriptedModel([FinalResponse(content="saved")]))
    with TestClient(app, base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer fixture", "Origin": "http://127.0.0.1:8765"}) as api:
        thread = api.post("/v1/threads", json={"command_id": "thread"}).json()
        receipt = api.post(f"/v1/threads/{thread['thread_id']}/runs", json={"command_id": "run", "text": "save", "intent": "chat", "mode": "fast", "memory_save": {"content": "synthetic"}}).json()
        route = f"/v1/runs/{receipt['run_id']}"
        for _ in range(100):
            detail = api.get(route).json()
            if not detail["driver_active"] and detail["status"] != "running":
                break
            time.sleep(.02)
        request = detail["memory_save"]
        assert request["status"] == "awaiting_confirmation"
        assert api.get("/v1/memory/records").json()["items"] == []
        assert api.post(route + "/memory-save/confirm", json={"command_id": "bad", "approved_digest": "0" * 64}).status_code == 409
        body = {"command_id": "confirm", "approved_digest": request["digest"]}
        committed = api.post(route + "/memory-save/confirm", json=body).json()
        assert committed["status"] == "committed" and committed["record_id"]
        assert api.post(route + "/memory-save/confirm", json={**body, "command_id": "duplicate"}).json() == committed
        assert len(api.get("/v1/memory/records").json()["items"]) == 1


def test_tui_structured_save_and_csv_template(tmp_path):
    from kong.tui.app import KongApp, MemorySaveScreen
    from textual.widgets import Select, TextArea, Input

    async def check():
        models = iter([
            ScriptedModel([FinalResponse(content="saved")]),
            ScriptedModel([
                Act(actions=[Action(name="read_file", arguments={"path": "input.csv"})]),
                Act(actions=[Action(name="write_file", arguments={"path": "summary.json", "content": '{"row_count":1}'})]),
                Act(actions=[Action(name="read_file", arguments={"path": "summary.json"})]),
                FinalResponse(content="ready", evidence_ids=["a3"]),
            ]),
        ])
        async with LocalClient(tmp_path, model_factory=lambda: next(models)) as client:
            (client.service.factory.workspace.root / "input.csv").write_text("name\nfixture\n", encoding="utf-8")
            tui = KongApp(client)
            async with tui.run_test(size=(130, 32)) as pilot:
                await pilot.pause()
                tui.query_one("#intent", Select).value = "remember"
                tui.query_one("#composer", TextArea).load_text("synthetic preference")
                await tui.action_send()
                await client.wait(tui.current)
                await tui.refresh_state()
                assert tui.detail["memory_save"]["status"] == "awaiting_confirmation"
                await pilot.press("ctrl+s")
                await pilot.pause()
                assert isinstance(tui.screen, MemorySaveScreen)
                await pilot.click("#confirm-save")
                await pilot.pause(.2)
                assert len((await client.memory_records())["items"]) == 1
                await tui.action_new_thread()
                tui.query_one("#intent", Select).value = "task"
                tui.query_one("#template", Select).value = "csv_row_count"
                tui.query_one("#csv-source", Input).value = "input.csv"
                tui.query_one("#composer", TextArea).load_text("count rows")
                await tui.action_send()
                await client.wait(tui.current)
                await tui.refresh_state()
                assert tui.detail["outcome_kind"] == "task_accepted"
    asyncio.run(check())
