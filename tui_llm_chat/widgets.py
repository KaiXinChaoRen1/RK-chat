from __future__ import annotations

from textual import events
from textual.containers import VerticalScroll
from textual.message import Message as TextualMessage
from textual.widgets import ListItem, ListView, Static, TextArea

from .models import Conversation, Message


class ChatInput(TextArea):
    """底部聊天输入框。

    交互约定（与主链路解耦，App 只关心 Submitted.text）：
    - Enter 发送：拦掉 TextArea 默认的"插入换行"，改成向上抛 Submitted。
    - Alt+Enter 换行：手动插入一个换行符。
    - 高度按内容在 1~3 行之间自适应；超过 3 行后高度封顶，框内自行滚动。
      量的是 wrapped_document.height（折行后的可见行数），所以一行打太长
      被自动折行也会照样把框撑高，不会把字顶没。
    """

    MAX_VISIBLE_LINES = 3

    class Submitted(TextualMessage):
        def __init__(self, text: str) -> None:
            self.text = text
            super().__init__()

    def on_mount(self) -> None:
        self._fit_height()

    def on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.prevent_default()
            event.stop()
            self.post_message(self.Submitted(self.text))
        elif event.key == "alt+enter":
            event.prevent_default()
            event.stop()
            self.insert("\n")

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        # 内容变化后才重新量行数：放在 on_key 里会因为字符还没插入而少算一行。
        self._fit_height()

    def clear_input(self) -> None:
        self.text = ""
        self._fit_height()

    def _fit_height(self) -> None:
        visible = max(1, min(self.MAX_VISIBLE_LINES, self.wrapped_document.height))
        # +2 是给这个框自己的上下边框留位；height 是含边框的整框高度。
        self.styles.height = visible + 2


class ConversationList(ListView):
    async def load_conversations(
        self,
        conversations: list[Conversation],
        selected_id: int | None,
    ) -> None:
        self.clear()
        selected_index = 0
        for index, conversation in enumerate(conversations):
            item = ListItem(Static(_conversation_label(conversation)))
            item.conversation_id = conversation.id  # type: ignore[attr-defined]
            self.append(item)
            if conversation.id == selected_id:
                selected_index = index
        if conversations:
            self.index = selected_index


class MessageBubble(Static):
    """一条消息的气泡。

    说话人放到边框标题上（"你" / "助手"），正文放框内：
    用户用橙框、助手用蓝框，靠颜色区分谁说的，比每行前缀更直观。
    生成期间的"实时助手气泡"也是这个类，只是正文会被不断 set_body 覆盖。
    """

    def __init__(self, role: str, content: str = "") -> None:
        super().__init__(_bubble_body(content))
        self.role = role

    def on_mount(self) -> None:
        if self.role == "user":
            self.add_class("-user")
            self.border_title = "你"
        else:
            self.add_class("-assistant")
            self.border_title = "助手"

    def set_body(self, content: str) -> None:
        self.update(_bubble_body(content))


class MessageArea(VerticalScroll):
    """对话区：每条消息渲染成一个气泡。

    一问一答的关键在底部那个"实时助手气泡"(_live)：
    - 用户发完消息后先挂一个小气泡，正文为空、显示"接口请求中…"等状态；
    - 流式正文到达后只更新这一个气泡的正文，不重建整页，避免每个分片都重排闪烁；
    - 一轮结束时把它"定格"(finalize_live)留在原地，下次切换会话再从库里整体重建。
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._live: MessageBubble | None = None

    async def show_messages(self, messages: list[Message]) -> None:
        # 整体重建历史气泡；这会顺带移除上一轮残留的实时气泡。
        await self.remove_children()
        self._live = None
        if messages:
            await self.mount_all([MessageBubble(m.role, m.content) for m in messages])
        else:
            await self.mount(Static("在下方输入框开始新的对话。", id="empty-hint"))
        self.scroll_end(animate=False)

    async def start_live_assistant(self, status: str) -> None:
        """挂出底部的实时助手气泡，正文先放等待状态文字。"""
        if self._live is not None:
            await self._live.remove()
        self._live = MessageBubble("assistant", status)
        await self.mount(self._live)
        self.scroll_end(animate=False)

    def set_live_status(self, status: str) -> None:
        """更新等待状态（如"接口请求中…"），此时还没有正文。"""
        if self._live is not None:
            self._live.set_body(status)
            self._live.border_subtitle = None
            self.scroll_end(animate=False)

    def update_live_stream(self, text: str) -> None:
        """流式正文到达时刷新实时气泡正文，并在标题角标上标"生成中…"。"""
        if self._live is not None:
            self._live.set_body(text)
            self._live.border_subtitle = "生成中…"
            self.scroll_end(animate=False)

    def finalize_live(self, final_text: str, subtitle: str | None = None) -> None:
        """一轮结束：把实时气泡定格成最终内容并松开引用，留在页面上。"""
        if self._live is not None:
            self._live.set_body(final_text)
            self._live.border_subtitle = subtitle
            self._live = None


def _bubble_body(content: str) -> str:
    return content.rstrip() if content.strip() else "…"


def _conversation_label(conversation: Conversation) -> str:
    return f"{conversation.title}\n{conversation.provider} / {conversation.model}"
