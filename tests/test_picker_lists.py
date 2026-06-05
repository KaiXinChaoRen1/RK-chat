"""Headless regression checks for the keyboard-first picker lists.

Drives the real screens with Textual's Pilot under the real app CSS (so the
20-row max-height that creates the scrollbar is in effect) and asserts that the
highlight never disappears and the highlighted row stays on-screen — including
the reported case: pressing ↓ past the last row of a scrolled list.
"""

import asyncio

from textual.app import App
from textual.widgets import ListView

from tui_llm_chat.app import (
    ChatApp,
    ModelSelectScreen,
    ResumeConversationScreen,
)
from tui_llm_chat.models import Conversation, ProviderConfig


def make_providers(n: int) -> dict[str, ProviderConfig]:
    models = tuple(f"model-{i:02d}" for i in range(n))
    return {
        "prov": ProviderConfig(
            name="prov", type="openai", base_url="http://x", api_key_env="X",
            default_model=models[0], api_key="k", models=models,
        )
    }


class Host(App):
    CSS = ChatApp.CSS

    def __init__(self, screen_factory):
        super().__init__()
        self._screen_factory = screen_factory

    async def on_mount(self):
        await self.push_screen(self._screen_factory())


def list_state(lv: ListView):
    idx = lv.index
    child = lv.highlighted_child
    classed = [i for i, it in enumerate(lv.children)
               if getattr(it, "highlighted", False)]
    return idx, child, classed


def row_visible(lv: ListView) -> bool:
    child = lv.highlighted_child
    if child is None:
        return False
    cr = lv.content_region
    wr = child.region
    return wr.y >= cr.y and (wr.y + wr.height) <= (cr.y + cr.height)


def assert_consistent(lv: ListView, where: str, allow_disabled=False):
    idx, child, classed = list_state(lv)
    assert child is not None, f"{where}: no highlighted child (index={idx})"
    assert classed == [idx], f"{where}: -highlight class on {classed}, index={idx}"
    assert row_visible(lv), f"{where}: highlighted row off-screen (index={idx})"
    if not allow_disabled:
        assert not child.disabled, f"{where}: highlight on a disabled row {idx}"


async def check_model_screen():
    n = 60
    app = Host(lambda: ModelSelectScreen(make_providers(n), "prov", "model-00"))
    async with app.run_test(size=(100, 50)) as pilot:
        await pilot.pause()
        lv = app.screen.query_one("#model-list", ListView)
        assert len(lv.children) == n
        assert lv.max_scroll_y > 0, "list is not actually scrolling; test is moot"

        # Down past the end — the exact reported scenario.
        for _ in range(n + 8):
            await pilot.press("down")
            await pilot.pause()
            assert_consistent(lv, "model down")
        assert lv.index == n - 1, f"expected last index, got {lv.index}"

        # Back up past the top.
        for _ in range(n + 8):
            await pilot.press("up")
            await pilot.pause()
            assert_consistent(lv, "model up")
        assert lv.index == 0, f"expected first index, got {lv.index}"

        # Filter, then navigate the filtered subset.
        for ch in "model-5":
            await pilot.press(ch)
        await pilot.pause()
        assert_consistent(lv, "model filtered")
        for _ in range(20):
            await pilot.press("down")
            await pilot.pause()
            assert_consistent(lv, "model filtered down")
    print("model screen: OK")


async def check_resume_screen():
    active = [
        Conversation(id=i, title=f"active {i}", provider="prov", model="m",
                     created_at="t", updated_at="t", archived=False)
        for i in range(30)
    ]
    archived = [
        Conversation(id=100 + i, title=f"archived {i}", provider="prov",
                     model="m", created_at="t", updated_at="t", archived=True)
        for i in range(30)
    ]
    app = Host(lambda: ResumeConversationScreen(active, archived, selected_id=5))
    async with app.run_test(size=(100, 50)) as pilot:
        await pilot.pause()
        lv = app.screen.query_one("#resume-list", ListView)
        assert lv.max_scroll_y > 0, "resume list not scrolling; test is moot"
        # Two disabled section headers ("活动对话" / "归档对话") are interleaved;
        # the highlight must hop over them and never land on a disabled row.
        for _ in range(len(active) + len(archived) + 8):
            await pilot.press("down")
            await pilot.pause()
            assert_consistent(lv, "resume down")
        for _ in range(len(active) + len(archived) + 8):
            await pilot.press("up")
            await pilot.pause()
            assert_consistent(lv, "resume up")
    print("resume screen: OK")


async def main():
    await check_model_screen()
    await check_resume_screen()
    print("ALL OK")


asyncio.run(main())
