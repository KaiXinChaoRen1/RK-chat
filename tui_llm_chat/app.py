from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from time import monotonic
from typing import Optional

from textual import events
from textual.app import App, ComposeResult
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.fuzzy import Matcher
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Input,
    ListItem,
    ListView,
    SelectionList,
    Static,
)
from textual.widgets.selection_list import Selection

from .db import DB, NEW_CHAT_TITLE
from .llm import LLMError, OpenAICompatibleClient
from .models import AppConfig, Conversation, ProviderConfig
from .widgets import ChatInput, MessageArea


class PickerListView(ListView):
    """ListView for keyboard-first pickers whose focus stays on a search Input.

    The only thing we change about the stock ListView is the mouse wheel: it
    should move the highlighted row (like ↑/↓), not scroll the viewport and
    leave the selection off-screen. Highlighting and scroll-into-view are left
    entirely to ListView.watch_index — re-implementing them by hand is what used
    to fight the framework and drop the highlight at the bottom of a long list.
    """

    def _on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        event.prevent_default()
        event.stop()
        self.action_cursor_down()

    def _on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        event.prevent_default()
        event.stop()
        self.action_cursor_up()


@dataclass(frozen=True)
class ProviderSetupResult:
    name: str
    base_url: str
    api_key: str
    default_model: str
    models: tuple[str, ...]


class ProviderSetupScreen(ModalScreen[Optional[ProviderSetupResult]]):
    def __init__(
        self, llm: OpenAICompatibleClient, existing_provider_names: set[str]
    ) -> None:
        super().__init__()
        self.llm = llm
        self.existing_provider_names = existing_provider_names
        self.models: list[str] = []
        self.models_source: tuple[str, str] | None = None

    def compose(self) -> ComposeResult:
        # 自上而下就是操作顺序：填名称/URL/密钥 → 拉取 → 选/改默认模型 → 保存。
        # 把"拉取"和"保存/取消"分开：拉取贴在它要用的输入下面，提交动作沉到底部。
        with Container(id="provider-dialog"):
            with Container(id="provider-fields"):
                yield Input(placeholder="服务商名称，例如 openai", id="provider-name")
                yield Input(
                    placeholder="Base URL，例如 https://api.openai.com/v1",
                    id="provider-base-url",
                )
                yield Input(placeholder="API 密钥", password=True, id="provider-api-key")
            yield Button("拉取模型", id="fetch-models")
            yield Static("", id="provider-status")
            # 拉取到的模型默认全选；不想要的用空格/点击取消，保存时把选中的全部写入。
            with VerticalScroll(id="provider-models-scroll"):
                yield SelectionList(id="provider-models-list")
            with Horizontal(id="provider-actions"):
                yield Button("保存", id="save-provider", variant="success")
                yield Button("取消", id="cancel-provider")

    def on_mount(self) -> None:
        # 标题挂到边框上，省掉一行游离粗体文字。
        self.query_one("#provider-dialog").border_title = "添加 OpenAI 兼容服务商"
        self.query_one("#provider-models-list").border_title = "可用模型（默认全选，取消不要的）"
        self.query_one("#provider-name", Input).focus()

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel-provider":
            self.dismiss(None)
        elif event.button.id == "fetch-models":
            await self.fetch_models()
        elif event.button.id == "save-provider":
            self.save_provider()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        # 在 API 密钥框回车直接拉取；其余输入框回车不触发提交，避免误保存。
        if event.input.id == "provider-api-key":
            await self.fetch_models()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id not in {"provider-base-url", "provider-api-key"}:
            return
        if self.models_source is None:
            return
        if self.current_model_source() == self.models_source:
            return
        self.clear_fetched_models()
        self.set_status("Base URL 或 API 密钥已变化，请重新拉取模型。")

    async def fetch_models(self) -> None:
        base_url = self.query_one("#provider-base-url", Input).value.strip()
        api_key = self.query_one("#provider-api-key", Input).value.strip()
        if not base_url or not api_key:
            self.clear_fetched_models()
            self.set_status("拉取模型前必须先填写 Base URL 和 API 密钥。")
            return

        self.clear_fetched_models()
        self.set_status("正在拉取模型...")
        try:
            fetched_models = await self.llm.list_models(base_url, api_key)
        except LLMError as exc:
            self.set_status(f"出错：{exc}")
            return

        if not fetched_models:
            # 真实外部边界：服务商可达但没返回任何模型，直接暴露，别静默继续。
            self.set_status("服务商没有返回任何模型，无法保存。请检查 Base URL 是否正确。")
            return
        self.models = fetched_models
        self.models_source = (base_url, api_key)
        self.set_class(True, "-provider-models-loaded")
        selection_list = self.query_one("#provider-models-list", SelectionList)
        # initial_state=True：每项默认勾选。
        selection_list.add_options([Selection(model, model, True) for model in self.models])
        self.set_status(f"已拉取 {len(self.models)} 个模型，默认全选。取消不需要的，再点保存。")

    def save_provider(self) -> None:
        name = self.query_one("#provider-name", Input).value.strip()
        base_url = self.query_one("#provider-base-url", Input).value.strip()
        api_key = self.query_one("#provider-api-key", Input).value.strip()
        if not name or not base_url or not api_key:
            self.set_status("服务商名称、Base URL、API 密钥都必须填写。")
            return
        if name in self.existing_provider_names:
            self.set_status(f"服务商名称已存在：{name}。请换一个名称，避免覆盖已有配置。")
            return
        if not self.models:
            self.set_status("请先拉取模型，确认服务商可用后再保存。")
            return
        if self.models_source != (base_url, api_key):
            self.clear_fetched_models()
            self.set_status("Base URL 或 API 密钥已变化，请重新拉取模型。")
            return
        # 按拉取顺序保留勾选的模型，首个作默认模型——顺序可预测，便于排查。
        selected = set(self.query_one("#provider-models-list", SelectionList).selected)
        chosen = [model for model in self.models if model in selected]
        if not chosen:
            self.set_status("至少勾选一个模型再保存。")
            return

        self.dismiss(
            ProviderSetupResult(
                name=name,
                base_url=base_url,
                api_key=api_key,
                default_model=chosen[0],
                models=tuple(chosen),
            )
        )

    def set_status(self, message: str) -> None:
        self.query_one("#provider-status", Static).update(message)

    def current_model_source(self) -> tuple[str, str]:
        base_url = self.query_one("#provider-base-url", Input).value.strip()
        api_key = self.query_one("#provider-api-key", Input).value.strip()
        return (base_url, api_key)

    def clear_fetched_models(self) -> None:
        self.models = []
        self.models_source = None
        self.set_class(False, "-provider-models-loaded")
        self.query_one("#provider-models-list", SelectionList).clear_options()


class ModelSelectScreen(ModalScreen[Optional[tuple[str, str]]]):
    """聊天时切换模型：顶部搜索框过滤 + 列表选择，选中后返回 (服务商, 模型)。

    交互约定（焦点始终在搜索框，不用切焦点）：
    - 打字：模糊过滤模型，命中的字符高亮，按匹配度排序。
    - ↑/↓：移动列表里的高亮项（在单行搜索框里这两个键本来没用，借来导航）。
    - Enter：选中当前高亮项；Esc：取消。
    用框架自带的 Matcher（命令面板同款），不自己写匹配算法。
    """

    BINDINGS = [("escape", "dismiss_none", "取消")]

    def __init__(
        self,
        providers: dict[str, ProviderConfig],
        current_provider: str,
        current_model: str,
    ) -> None:
        super().__init__()
        # 把每个服务商已知的模型展开成一个扁平列表，每项是 (服务商名, 模型名)。
        # 通过 UI 添加并拉取过的服务商有完整模型列表；只在 config.yaml 里声明、
        # 还没拉取过的服务商只有一个默认模型，这里至少把默认模型列出来可选。
        self.options: list[tuple[str, str]] = []
        for name, provider in providers.items():
            models = provider.models or (provider.default_model,)
            for model in models:
                self.options.append((name, model))
        self.current = (current_provider, current_model)

    def compose(self) -> ComposeResult:
        with Container(id="model-dialog"):
            yield Input(
                placeholder="输入关键词过滤模型…（↑↓ 选择，Enter 确认，Esc 取消）",
                id="model-search",
            )
            yield PickerListView(id="model-list")

    async def on_mount(self) -> None:
        # 标题挂到对话框边框上，省掉一整行游离文字。
        self.query_one("#model-dialog").border_title = "选择模型"
        await self._rebuild("")
        self.query_one("#model-search", Input).focus()

    async def _rebuild(self, query: str) -> None:
        """按当前搜索词重建列表。空状态分两种、各说清楚，方便定位。"""
        list_view = self.query_one("#model-list", ListView)

        if not self.options:
            await _replace_list_items(
                list_view,
                [self._note_item("未添加服务商，按 Ctrl+P 添加并拉取模型")],
                selected_index=0,
            )
            return

        query = query.strip()
        if not query:
            # 无查询：原顺序全列，高亮当前正在用的模型。
            selected_index = 0
            items: list[ListItem] = []
            for index, (provider, model) in enumerate(self.options):
                items.append(self._option_item(provider, model, f"{provider} / {model}"))
                if (provider, model) == self.current:
                    selected_index = index
            await _replace_list_items(list_view, items, selected_index)
            return

        matcher = Matcher(query)
        scored: list[tuple[float, str, str]] = []
        for provider, model in self.options:
            text = f"{provider} / {model}"
            score = matcher.match(text)
            if score > 0:
                scored.append((score, provider, model))
        scored.sort(key=lambda item: item[0], reverse=True)

        if not scored:
            await _replace_list_items(
                list_view,
                [self._note_item("无匹配项")],
                selected_index=0,
            )
            return

        items = []
        for _score, provider, model in scored:
            renderable = matcher.highlight(f"{provider} / {model}")
            items.append(self._option_item(provider, model, renderable))
        await _replace_list_items(list_view, items, selected_index=0)

    def _option_item(self, provider: str, model: str, renderable) -> ListItem:
        item = ListItem(Static(renderable))
        item.provider_name = provider  # type: ignore[attr-defined]
        item.model_name = model  # type: ignore[attr-defined]
        return item

    def _note_item(self, text: str) -> ListItem:
        # 空状态占位项：不带 provider/model，确认时会被忽略，不会误关弹窗。
        return ListItem(Static(text), classes="model-note")

    def _move(self, delta: int) -> None:
        list_view = self.query_one("#model-list", ListView)
        _move_list_selection(list_view, delta)

    def _confirm(self, item: ListItem | None) -> None:
        provider = getattr(item, "provider_name", None)
        model = getattr(item, "model_name", None)
        if provider is None or model is None:
            return  # 空状态项或无高亮：不关闭，让用户继续操作。
        self.dismiss((str(provider), str(model)))

    def on_key(self, event: events.Key) -> None:
        if event.key == "down":
            event.prevent_default()
            event.stop()
            self._move(1)
        elif event.key == "up":
            event.prevent_default()
            event.stop()
            self._move(-1)

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        event.prevent_default()
        event.stop()
        self._move(1)

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        event.prevent_default()
        event.stop()
        self._move(-1)

    async def on_input_changed(self, event: Input.Changed) -> None:
        await self._rebuild(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._confirm(self.query_one("#model-list", ListView).highlighted_child)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        # 鼠标点选某项。
        self._confirm(event.item)

    def action_dismiss_none(self) -> None:
        self.dismiss(None)


class ResumeConversationScreen(ModalScreen[Optional[int]]):
    """用命令面板样式选择会话，替代常驻侧栏。

    列表内容来自原侧栏：活动对话在前，归档对话在后。归档项只负责打开会话；
    是否恢复仍由 /restore 显式触发，避免切换历史时偷偷改变会话状态。
    """

    BINDINGS = [("escape", "dismiss_none", "取消")]

    def __init__(
        self,
        active: list[Conversation],
        archived: list[Conversation],
        selected_id: int | None,
    ) -> None:
        super().__init__()
        self.active = active
        self.archived = archived
        self.selected_id = selected_id

    def compose(self) -> ComposeResult:
        with Container(id="resume-dialog"):
            yield Input(
                placeholder="输入关键词过滤对话…（↑↓ 选择，Enter 确认，Esc 取消）",
                id="resume-search",
            )
            items, _selected_index = self._list_items("")
            yield PickerListView(*items, id="resume-list")

    def on_mount(self) -> None:
        self.query_one("#resume-dialog").border_title = "/resume 切换对话"
        self.call_after_refresh(self._focus_search)

    async def _rebuild(self, query: str) -> None:
        list_view = self.query_one("#resume-list", ListView)
        items, selected_index = self._list_items(query.strip())
        await _replace_list_items(list_view, items, selected_index)

    def _focus_search(self) -> None:
        list_view = self.query_one("#resume-list", ListView)
        _items, selected_index = self._list_items(
            self.query_one("#resume-search", Input).value.strip()
        )
        list_view.index = selected_index
        self.query_one("#resume-search", Input).focus()

    def _list_items(self, query: str) -> tuple[list[ListItem], int]:
        rows = self._conversation_rows(query)
        if not rows:
            return ([self._note_item("没有匹配的对话")], 0)

        items: list[ListItem] = []
        last_section = None
        first_conversation_index: int | None = None
        selected_index: int | None = None
        for conversation, section, renderable in rows:
            if section != last_section:
                items.append(
                    self._section_item(
                        "活动对话" if section == "active" else "归档对话"
                    )
                )
                last_section = section
            item = self._conversation_item(conversation, renderable)
            items.append(item)
            item_index = len(items) - 1
            if first_conversation_index is None:
                first_conversation_index = item_index
            if conversation.id == self.selected_id:
                selected_index = item_index
        return (items, selected_index or first_conversation_index or 0)

    def _conversation_rows(
        self, query: str
    ) -> list[tuple[Conversation, str, object]]:
        grouped = [("active", self.active), ("archived", self.archived)]
        if not query:
            return [
                (conversation, section, _resume_label(conversation))
                for section, conversations in grouped
                for conversation in conversations
            ]

        matcher = Matcher(query)
        scored: list[tuple[float, int, Conversation, str, object]] = []
        order = 0
        for section, conversations in grouped:
            for conversation in conversations:
                text = _resume_label(conversation)
                score = matcher.match(text)
                if score > 0:
                    scored.append(
                        (score, order, conversation, section, matcher.highlight(text))
                    )
                order += 1
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [
            (conversation, section, renderable)
            for _score, _order, conversation, section, renderable in scored
        ]

    def _conversation_item(self, conversation: Conversation, renderable: object) -> ListItem:
        item = ListItem(Static(renderable))
        item.conversation_id = conversation.id  # type: ignore[attr-defined]
        return item

    def _section_item(self, title: str) -> ListItem:
        return ListItem(Static(title), classes="resume-section", disabled=True)

    def _note_item(self, text: str) -> ListItem:
        return ListItem(Static(text), classes="resume-note")

    def _move(self, delta: int) -> None:
        list_view = self.query_one("#resume-list", ListView)
        _move_list_selection(list_view, delta)

    def _confirm(self, item: ListItem | None) -> None:
        conversation_id = getattr(item, "conversation_id", None)
        if conversation_id is None:
            return
        self.dismiss(int(conversation_id))

    def on_key(self, event: events.Key) -> None:
        if event.key == "down":
            event.prevent_default()
            event.stop()
            self._move(1)
        elif event.key == "up":
            event.prevent_default()
            event.stop()
            self._move(-1)

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        event.prevent_default()
        event.stop()
        self._move(1)

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        event.prevent_default()
        event.stop()
        self._move(-1)

    async def on_input_changed(self, event: Input.Changed) -> None:
        await self._rebuild(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._confirm(self.query_one("#resume-list", ListView).highlighted_child)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        self._confirm(event.item)

    def action_dismiss_none(self) -> None:
        self.dismiss(None)


@dataclass(frozen=True)
class CommandOption:
    command: str
    description: str


COMMAND_OPTIONS: tuple[CommandOption, ...] = (
    CommandOption("/new", "新建对话"),
    CommandOption("/resume", "切换对话"),
    CommandOption("/model", "切换模型"),
    CommandOption("/provider", "添加 OpenAI-compatible 服务商"),
    CommandOption("/archive", "归档当前对话"),
    CommandOption("/restore", "恢复当前归档对话"),
    CommandOption("/regen", "重新生成上一条助手回复"),
)


async def _replace_list_items(
    list_view: ListView, items: list[ListItem], selected_index: int
) -> None:
    """Rebuild a single-select picker list and highlight `selected_index`.

    Assigning `list_view.index` is all that's needed: ListView.watch_index
    toggles the `-highlight` class on the right row and scrolls it into view
    (deferring the scroll via call_after_refresh when the freshly mounted rows
    aren't laid out yet). We deliberately do NOT touch highlight state by hand —
    that hand-rolled syncing is what previously raced the framework and left the
    bottom row of a scrolled list with no visible highlight.

    `selected_index` always points at an enabled row (callers pass the current
    option or the first real entry, never a disabled section header).
    """
    await list_view.clear()  # also resets index to None
    if not items:
        return
    await list_view.extend(items)
    list_view.index = selected_index


def _move_list_selection(list_view: ListView, delta: int) -> None:
    """Move the highlight by one row using the stock cursor actions.

    They skip disabled rows, stop cleanly at both ends (no wrap), and the
    resulting index change drives highlight + scroll-into-view through
    watch_index. Focus can stay on the search Input; these don't need it.
    """
    if delta > 0:
        list_view.action_cursor_down()
    else:
        list_view.action_cursor_up()


class CommandHelpScreen(ModalScreen[Optional[str]]):
    """命令选择弹窗：过滤/选择命令，确认后把命令交回主 App 执行。"""

    BINDINGS = [("escape", "dismiss_none", "取消")]

    def compose(self) -> ComposeResult:
        with Container(id="command-dialog"):
            yield Input(
                placeholder="过滤命令",
                id="command-search",
            )
            yield PickerListView(id="command-list")

    async def on_mount(self) -> None:
        self.query_one("#command-dialog").border_title = "/help 命令"
        await self._rebuild("")
        self.query_one("#command-search", Input).focus()

    async def _rebuild(self, query: str) -> None:
        command_list = self.query_one("#command-list", ListView)

        query = query.strip()
        if not query:
            await _replace_list_items(
                command_list,
                [
                    self._command_item(option, self._command_label(option))
                    for option in COMMAND_OPTIONS
                ],
                selected_index=0,
            )
            return

        matcher = Matcher(query)
        scored: list[tuple[float, int, CommandOption, object]] = []
        for index, option in enumerate(COMMAND_OPTIONS):
            label = self._command_label(option)
            score = matcher.match(label)
            if score > 0:
                scored.append((score, index, option, matcher.highlight(label)))
        scored.sort(key=lambda item: (-item[0], item[1]))

        if not scored:
            await _replace_list_items(
                command_list,
                [ListItem(Static("无匹配命令"), classes="command-note")],
                selected_index=0,
            )
            return

        await _replace_list_items(
            command_list,
            [
                self._command_item(option, renderable)
                for _score, _index, option, renderable in scored
            ],
            selected_index=0,
        )

    def _command_label(self, option: CommandOption) -> str:
        return f"{option.command:<10} {option.description}"

    def _command_item(self, option: CommandOption, renderable: object) -> ListItem:
        item = ListItem(Static(renderable))
        item.command = option.command  # type: ignore[attr-defined]
        return item

    def _move(self, delta: int) -> None:
        command_list = self.query_one("#command-list", ListView)
        _move_list_selection(command_list, delta)

    def _confirm(self, item: ListItem | None) -> None:
        command = getattr(item, "command", None)
        if command is None:
            return
        self.dismiss(str(command))

    def on_key(self, event: events.Key) -> None:
        if event.key == "down":
            event.prevent_default()
            event.stop()
            self._move(1)
        elif event.key == "up":
            event.prevent_default()
            event.stop()
            self._move(-1)

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        event.prevent_default()
        event.stop()
        self._move(1)

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        event.prevent_default()
        event.stop()
        self._move(-1)

    async def on_input_changed(self, event: Input.Changed) -> None:
        await self._rebuild(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._confirm(self.query_one("#command-list", ListView).highlighted_child)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        self._confirm(event.item)

    def action_dismiss_none(self) -> None:
        self.dismiss(None)


class ChatApp(App[None]):
    STREAM_RENDER_INTERVAL_SECONDS = 0.04

    CSS = """
    Screen {
        layout: vertical;
    }

    #main {
        height: 1fr;
    }

    #topbar {
        height: 1;
        padding: 0 1;
        background: $background;
        color: $text-muted;
    }

    #right {
        width: 1fr;
        border: none;
    }

    #messages {
        height: 1fr;
        padding: 0 2;
        scrollbar-gutter: stable;
        scrollbar-size-vertical: 1;
    }

    MessageBubble {
        height: auto;
        width: 1fr;
        margin: 1 0 0 0;
        padding: 0;
        border: none;
    }

    MessageBubble.-user {
        color: $text;
        padding: 0 0 0 1;
        border-left: outer $warning 70%;
    }

    MessageBubble.-assistant {
        color: $text;
        padding: 0 0 0 1;
        border-left: outer $primary 70%;
    }

    MessageBubble.-assistant.-status-active {
        border-left: outer $primary;
    }

    MessageBubble.-assistant.-status-warning {
        border-left: outer $warning;
    }

    MessageBubble.-assistant.-status-error {
        border-left: outer $error;
    }

    MessageBubble.-assistant.-status-muted {
        border-left: outer $secondary;
    }

    .message-label {
        height: 1;
        width: 1fr;
        padding: 0;
        margin: 0;
        color: $text-muted;
        border: none;
    }

    .message-body {
        width: 1fr;
        height: auto;
        padding: 0;
        margin: 0;
        border: none;
    }

    MessageBubble Markdown.message-body {
        background: $background;
        color: $text;
        padding: 0;
    }

    MessageBubble MarkdownHeader {
        color: $text;
        background: $background;
        margin: 1 0 0 0;
    }

    MessageBubble MarkdownH1,
    MessageBubble MarkdownH2,
    MessageBubble MarkdownH3,
    MessageBubble MarkdownH4,
    MessageBubble MarkdownH5,
    MessageBubble MarkdownH6 {
        color: $text;
        background: $background;
        text-style: bold;
    }

    MessageBubble MarkdownBlockQuote {
        background: $background;
        border-left: outer $secondary 45%;
        margin: 1 0;
        padding: 0 1;
    }

    MessageBubble MarkdownBlockQuote > BlockQuote {
        margin-left: 1;
        margin-top: 0;
    }

    MessageBubble MarkdownBullet {
        color: $text-muted;
    }

    MessageBubble MarkdownHorizontalRule {
        border-bottom: solid $secondary 45%;
    }

    MessageBubble MarkdownFence {
        margin: 1 0;
        background: $surface;
    }

    #empty-hint {
        color: $text-muted;
        margin: 1 0 0 0;
    }

    #input-row {
        height: auto;
        margin: 0 2 1 2;
    }

    #chat-input {
        width: 1fr;
        height: 3;
        border: round $secondary 40%;
    }

    #status {
        height: 1;
        padding: 0 1;
        background: $background;
        color: $text-muted;
    }

    /* 弹窗统一用「百分比 + 上限」：小终端按比例缩，大终端封顶不发散。*/
    ProviderSetupScreen {
        align: center middle;
    }

    /* 拉取前保持紧凑；拉取后扩展高度，把可变长内容限制在模型滚动区里。*/
    #provider-dialog {
        width: 90%;
        max-width: 80;
        height: auto;
        max-height: 90%;
        border: round $secondary;
        background: $surface;
        padding: 1 2;
    }

    ProviderSetupScreen.-provider-models-loaded #provider-dialog {
        height: 90%;
    }

    #provider-fields {
        height: auto;
    }

    /* 输入框紧凑排列；边框用同色深浅区分焦点。*/
    #provider-dialog Input {
        margin-bottom: 0;
        border: round $primary 40%;
    }
    #provider-dialog Input:focus {
        border: round $primary;
        background-tint: $background 0%;
    }

    /* 状态行：平时空着，拉取进度/报错才出现，整段可换行不截断（保证报错可读）。*/
    #provider-status {
        height: auto;
        margin-bottom: 1;
        color: $text-muted;
    }

    #provider-models-scroll {
        display: none;
        height: 1fr;
        min-height: 6;
        border: round $secondary;
    }

    ProviderSetupScreen.-provider-models-loaded #provider-models-scroll {
        display: block;
    }

    #provider-models-list {
        height: auto;
        border: none;
    }

    #provider-actions {
        height: 3;
        margin-top: 1;
    }

    ModelSelectScreen {
        align: center middle;
    }

    /* 高度贴合内容（auto），短列表是小框、不空旷；超过上限再让列表内部滚动。*/
    #model-dialog {
        width: 90%;
        max-width: 80;
        height: auto;
        max-height: 90%;
        border: round $secondary;
        background: $surface;
        padding: 1 2;
    }

    #model-search {
        height: 3;
        margin-bottom: 1;
    }

    #model-list {
        height: auto;
        max-height: 20;
        border: none;
        scrollbar-gutter: stable;
        scrollbar-size-vertical: 1;
    }

    /* 选中项必须明显：用实色背景而不是 30% 透明，否则在深色主题里几乎看不出
       选中状态，会被误以为"没有默认选中、方向键没反应"。焦点常驻在搜索框上、
       列表本身不获得焦点，所以这里不依赖 :focus，任何时候都画成高对比。 */
    #model-list > ListItem.-highlight,
    #resume-list > ListItem.-highlight,
    #command-list > ListItem.-highlight {
        color: $text;
        background: $primary;
        text-style: bold;
    }

    ResumeConversationScreen {
        align: center middle;
    }

    #resume-dialog {
        width: 90%;
        max-width: 88;
        height: auto;
        max-height: 90%;
        border: round $secondary;
        background: $surface;
        padding: 1 2;
    }

    #resume-search {
        height: 3;
        margin-bottom: 1;
    }

    #resume-list {
        height: auto;
        max-height: 24;
        border: none;
    }

    .resume-section {
        color: $text-muted;
        background: $surface;
    }

    .resume-note {
        color: $text-muted;
    }

    CommandHelpScreen {
        align: center middle;
    }

    #command-dialog {
        width: 90%;
        max-width: 72;
        height: auto;
        max-height: 90%;
        border: round $secondary;
        background: $surface;
        padding: 1 2;
    }

    #command-search {
        height: 3;
        margin-bottom: 1;
        border: round $secondary 40%;
    }

    #command-list {
        height: auto;
        max-height: 18;
        border: none;
    }

    .command-note {
        color: $text-muted;
    }
    """

    BINDINGS = [
        ("ctrl+n", "new_conversation", "新对话"),
        ("ctrl+p", "provider_setup", "添加服务商"),
        ("f2", "provider_setup", "添加服务商"),
        ("ctrl+t", "select_model", "选择模型"),
        ("ctrl+r", "regenerate", "重新生成"),
        ("f3", "archive_current", "归档/恢复"),
        ("ctrl+c", "cancel_generation", "停止"),
        ("escape", "cancel_generation", "停止"),
        ("ctrl+q", "quit", "退出"),
    ]

    def __init__(self, config: AppConfig, db: DB) -> None:
        super().__init__()
        self.config = config
        self.db = db
        self.llm = OpenAICompatibleClient(config)
        self.current_conversation: Conversation | None = None
        self.generation_task: asyncio.Task[None] | None = None
        self.draft_assistant = ""
        self.last_stream_rendered_at = 0.0
        self.is_generating = False
        self.new_chat_provider = config.default_provider
        self.new_chat_model = config.default_provider_config.default_model

    def compose(self) -> ComposeResult:
        yield Static("", id="topbar")
        with Horizontal(id="main"):
            with Vertical(id="right"):
                yield MessageArea(id="messages")
                with Horizontal(id="input-row"):
                    yield ChatInput(id="chat-input")
        yield Static("", id="status")

    async def on_mount(self) -> None:
        self.query_one("#chat-input").border_title = "输入消息，/help 查看命令"
        self.load_saved_providers()
        provider = self.config.providers[self.new_chat_provider]
        self.current_conversation = self.db.ensure_default_conversation(
            self.new_chat_provider,
            self.new_chat_model or provider.default_model,
        )
        await self.reload_messages()
        self.update_status()
        self.query_one("#chat-input", ChatInput).focus()

    async def on_unmount(self) -> None:
        if self.generation_task and not self.generation_task.done():
            self.generation_task.cancel()
            await asyncio.gather(self.generation_task, return_exceptions=True)

    async def on_chat_input_submitted(self, event: ChatInput.Submitted) -> None:
        text = event.text.strip()
        self.query_one("#chat-input", ChatInput).clear_input()
        if not text:
            return
        if text.startswith("/"):
            await self.handle_command(text)
            return
        if self.is_generating:
            self.show_status_message("正在生成中，按 Esc 或 Ctrl+C 停止。")
            return
        if self.current_conversation is None:
            conversation_id = self.db.create_conversation(
                NEW_CHAT_TITLE,
                self.new_chat_provider,
                self.new_chat_model,
            )
            self.current_conversation = self.db.get_conversation(conversation_id)
        if self.current_conversation is None:
            self.show_status_message("当前没有活动对话。")
            return

        self.db.add_message(
            self.current_conversation.id,
            "user",
            text,
            self.current_conversation.provider,
            self.current_conversation.model,
        )
        self.current_conversation = self.db.get_conversation(self.current_conversation.id)
        await self.query_one("#messages", MessageArea).append_message("user", text)
        self.start_generation()

    async def handle_command(self, raw: str) -> None:
        command, _, argument = raw.partition(" ")
        name = command[1:].strip().lower()
        if name == "new":
            await self.action_new_conversation()
        elif name == "resume":
            await self.action_resume_conversation(argument.strip())
        elif name == "model":
            await self.action_select_model()
        elif name == "provider":
            await self.action_provider_setup()
        elif name == "archive":
            await self.action_set_archive_state(True)
        elif name == "restore":
            await self.action_set_archive_state(False)
        elif name in {"regen", "regenerate"}:
            await self.action_regenerate()
        elif name == "help":
            self.action_command_help()
        elif not name:
            self.show_status_message("输入 /help 查看可用命令。")
        else:
            self.show_status_message(f"未知命令：/{name}。输入 /help 查看可用命令。")

    def action_command_help(self) -> None:
        self.push_screen(CommandHelpScreen(), callback=self.handle_command_help_result)

    def handle_command_help_result(self, command: str | None) -> None:
        if command is None:
            self.update_status()
            return
        self.run_worker(self.handle_command(command), exclusive=False)

    async def action_new_conversation(self) -> None:
        if self.is_generating:
            self.show_status_message("请先停止生成，再创建新对话。")
            return
        conversation_id = self.db.create_conversation(
            NEW_CHAT_TITLE,
            self.new_chat_provider,
            self.new_chat_model,
        )
        self.current_conversation = self.db.get_conversation(conversation_id)
        await self.reload_messages()
        self.update_status()
        self.query_one("#chat-input", ChatInput).focus()

    async def action_resume_conversation(self, query: str = "") -> None:
        if self.is_generating:
            self.show_status_message("请先停止生成，再切换对话。")
            return
        selected_id = self.current_conversation.id if self.current_conversation else None
        self.push_screen(
            ResumeConversationScreen(
                self.db.list_conversations(archived=False),
                self.db.list_conversations(archived=True),
                selected_id,
            ),
            callback=self.handle_resume_result,
        )
        if query:
            self.show_status_message("/resume 暂不接收参数，请在弹窗里过滤。")

    def handle_resume_result(self, conversation_id: int | None) -> None:
        if conversation_id is None:
            self.update_status()
            return
        self.run_worker(self.switch_conversation(conversation_id), exclusive=False)

    async def switch_conversation(self, conversation_id: int) -> None:
        conversation = self.db.get_conversation(conversation_id)
        if conversation is None:
            self.show_status_message("找不到该对话。")
            return
        self.current_conversation = conversation
        await self.reload_messages()
        self.update_status()
        self.query_one("#chat-input", ChatInput).focus()

    async def action_provider_setup(self) -> None:
        if self.is_generating:
            self.show_status_message("请先停止生成，再编辑服务商。")
            return
        self.push_screen(
            ProviderSetupScreen(self.llm, set(self.config.providers)),
            callback=self.handle_provider_setup_result,
        )

    def handle_provider_setup_result(self, result: ProviderSetupResult | None) -> None:
        if result is None:
            self.update_status()
            return
        # 用 Textual 的 worker 跑后续保存，框架会持有引用并捕获异常。
        # 不能用裸 asyncio.create_task：不保存引用时 task 可能被 GC 中途回收，
        # 导致保存 provider 静默失败。
        self.run_worker(self.save_provider_result(result), exclusive=False)

    async def action_select_model(self) -> None:
        if self.is_generating:
            self.show_status_message("请先停止生成，再切换模型。")
            return
        if self.current_conversation is None:
            self.show_status_message("当前没有活动对话。")
            return
        self.push_screen(
            ModelSelectScreen(
                self.config.providers,
                self.current_conversation.provider,
                self.current_conversation.model,
            ),
            callback=self.handle_model_select_result,
        )

    def handle_model_select_result(self, result: tuple[str, str] | None) -> None:
        if result is None or self.current_conversation is None:
            self.update_status()
            return
        provider_name, model = result
        if (
            provider_name == self.current_conversation.provider
            and model == self.current_conversation.model
        ):
            self.update_status()
            return
        self.db.update_conversation_model(self.current_conversation.id, provider_name, model)
        self.current_conversation = self.db.get_conversation(self.current_conversation.id)
        # 之后新建对话也沿用刚选的模型，符合"选了就一直用这个"的直觉。
        self.new_chat_provider = provider_name
        self.new_chat_model = model
        self.update_status(f"已切换到 {provider_name} / {model}")

    async def action_regenerate(self) -> None:
        if self.is_generating:
            self.show_status_message("正在生成中，按 Esc 或 Ctrl+C 停止。")
            return
        if self.current_conversation is None:
            self.show_status_message("当前没有活动对话。")
            return
        last = self.db.last_message(self.current_conversation.id)
        if last is None or last.role != "assistant":
            self.show_status_message("无法重新生成：最后一条不是助手回复。")
            return
        self.db.delete_message(last.id)
        await self.reload_messages()
        self.start_generation()

    def action_cancel_generation(self) -> None:
        if self.generation_task and not self.generation_task.done():
            self.generation_task.cancel()
            self.show_status_message("正在停止生成...")
            return
        self.exit()

    async def action_archive_current(self) -> None:
        await self.action_set_archive_state(
            not bool(self.current_conversation and self.current_conversation.archived)
        )

    async def action_set_archive_state(self, archived: bool) -> None:
        """显式归档或恢复当前对话；命令入口不做隐式猜测。"""
        if self.is_generating:
            self.show_status_message("请先停止生成，再归档对话。")
            return
        if self.current_conversation is None:
            self.show_status_message("当前没有活动对话。")
            return
        if self.current_conversation.archived == archived:
            self.show_status_message("当前对话已归档。" if archived else "当前对话未归档。")
            return

        self.db.set_conversation_archived(self.current_conversation.id, archived)

        if archived:
            # 归档后当前对话从活动区消失，切到剩下的第一条；一条都没有就新建。
            actives = self.db.list_conversations(archived=False)
            if actives:
                self.current_conversation = actives[0]
            else:
                conversation_id = self.db.create_conversation(
                    NEW_CHAT_TITLE, self.new_chat_provider, self.new_chat_model
                )
                self.current_conversation = self.db.get_conversation(conversation_id)
        else:
            self.current_conversation = self.db.get_conversation(self.current_conversation.id)

        await self.reload_messages()
        self.update_status("已归档对话" if archived else "已恢复对话")

    def load_saved_providers(self) -> None:
        for provider in self.db.list_saved_providers():
            self.config.providers[provider.name] = provider

    async def save_provider_result(self, result: ProviderSetupResult) -> None:
        provider = ProviderConfig(
            name=result.name,
            type="openai_compatible",
            base_url=result.base_url.rstrip("/"),
            api_key_env="",
            api_key=result.api_key,
            default_model=result.default_model,
            models=result.models,
        )
        self.db.save_provider(provider)
        self.config.providers[provider.name] = provider
        self.new_chat_provider = provider.name
        self.new_chat_model = provider.default_model

        conversation_id = self.db.create_conversation(
            NEW_CHAT_TITLE,
            provider.name,
            provider.default_model,
        )
        self.current_conversation = self.db.get_conversation(conversation_id)
        await self.reload_messages()
        self.update_status(f"服务商已保存：{provider.name}")
        self.query_one("#chat-input", ChatInput).focus()

    async def reload_messages(self) -> None:
        """从库里重新拉取当前对话的消息，整页重建消息块。
        切换会话、重生成、归档/恢复时调用；普通发消息只追加新消息块。"""
        messages = (
            self.db.list_messages(self.current_conversation.id)
            if self.current_conversation
            else []
        )
        await self.query_one("#messages", MessageArea).show_messages(messages)

    def start_generation(self) -> None:
        if self.current_conversation is None:
            self.show_status_message("当前没有活动对话。")
            return
        self.draft_assistant = ""
        self.last_stream_rendered_at = 0.0
        self.is_generating = True
        self.update_status()
        self.generation_task = asyncio.create_task(self.generate_assistant_reply())

    async def generate_assistant_reply(self) -> None:
        if self.current_conversation is None:
            return

        conversation = self.current_conversation
        area = self.query_one("#messages", MessageArea)
        # 用户发完后先挂出底部实时助手块，正文显示"接口请求中"。
        # 这里只报我们确实知道的事实（请求已发出、在等响应）；没有可靠的"思考中"
        # 信号就不假装有，免得误导——符合"问题尽早暴露、不偷偷兜底"。
        await area.start_live_assistant("接口请求中...")

        provider = self.config.providers.get(conversation.provider)
        if provider is None:
            await area.finalize_live(f"未知的服务商：{conversation.provider}", "出错")
            self.finish_generation()
            return

        try:
            history = self.db.recent_messages(
                conversation.id,
                self.config.chat.max_history_messages,
            )
            request_messages = self.llm.build_messages(history)
            async for chunk in self.llm.stream_chat(provider, conversation.model, request_messages):
                self.draft_assistant += chunk
                now = monotonic()
                if (
                    now - self.last_stream_rendered_at
                    >= self.STREAM_RENDER_INTERVAL_SECONDS
                ):
                    await area.update_live_stream(self.draft_assistant)
                    self.last_stream_rendered_at = now
        except asyncio.CancelledError:
            if self.draft_assistant:
                self.save_assistant_message(conversation)
                await area.finalize_live(self.draft_assistant, "已停止")
            else:
                await area.finalize_live("（已停止，未产生内容）", "已停止")
            self.finish_generation("已停止生成。")
            return
        except LLMError as exc:
            logging.error("LLM request failed: %s", exc)
            if self.draft_assistant:
                # 已收到部分正文：这段照常存库（保留真实产出），断线信息另起一行提示、不入库。
                self.save_assistant_message(conversation)
                await area.finalize_live(
                    f"{self.draft_assistant}\n\n已断线：{exc}", "已断线"
                )
            else:
                self.draft_assistant = f"出错：{exc}"
                self.save_assistant_message(conversation)
                await area.finalize_live(self.draft_assistant, "已断线")
            self.finish_generation("出错")
            return
        except Exception:
            logging.exception("Unexpected generation error.")
            self.draft_assistant = "出错：发生意外错误，详情见 data/app.log。"
            self.save_assistant_message(conversation)
            await area.finalize_live(self.draft_assistant, "出错")
            self.finish_generation("出错")
            return

        if self.draft_assistant:
            self.save_assistant_message(conversation)
            await area.finalize_live(self.draft_assistant, None)
        else:
            await area.finalize_live("（模型没有返回内容）", "空回复")
        self.finish_generation()

    def save_assistant_message(self, conversation: Conversation) -> None:
        # 只负责落库与同步当前对话对象；页面上那条消息块由 finalize_live 就地定格，
        # 不在这里整页重建——省得每轮结束都闪一下。
        self.db.add_message(
            conversation.id,
            "assistant",
            self.draft_assistant,
            conversation.provider,
            conversation.model,
        )
        self.current_conversation = self.db.get_conversation(conversation.id)

    def finish_generation(self, status: str | None = None) -> None:
        self.is_generating = False
        self.draft_assistant = ""
        self.update_status(status)

    def update_status(self, suffix: str | None = None) -> None:
        if self.current_conversation is None:
            topbar = "RK-chat | 没有对话"
            status = suffix or ""
        else:
            state = "生成中..." if self.is_generating else "就绪"
            if suffix:
                state = suffix
            topbar = (
                f"{self.current_conversation.title} | "
                f"{self.current_conversation.provider} / {self.current_conversation.model}"
            )
            status = state if self.is_generating or suffix else ""
        self.query_one("#topbar", Static).update(topbar)
        self.query_one("#status", Static).update(status)

    def show_status_message(self, message: str) -> None:
        self.query_one("#status", Static).update(message)


def _resume_label(conversation: Conversation) -> str:
    archive_marker = " [archived]" if conversation.archived else ""
    return (
        f"{conversation.title}{archive_marker}\n"
        f"{conversation.provider} / {conversation.model}"
    )
