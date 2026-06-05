from __future__ import annotations

from textual import events
from textual.containers import Container, VerticalScroll
from textual.message import Message as TextualMessage
from textual.widgets import Markdown, Static, TextArea

from .models import Message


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


class MessageBubble(Container):
    """一条消息块。

    消息用低对比度角色标签和左侧细线表达层级，不再套完整气泡框；
    助手消息最终渲染为 Markdown，流式过程中先按纯文本更新，避免频繁重排。
    方法名避免叫 _render，防止覆盖 Textual 内部渲染钩子。
    """

    def __init__(
        self,
        role: str,
        content: str = "",
        *,
        render_markdown: bool = False,
    ) -> None:
        super().__init__()
        self.role = role
        self.content = content
        self.render_markdown = render_markdown
        self.status: str | None = None
        self._label: Static | None = None
        self._body: Static | Markdown | None = None

    def compose(self):
        self._label = Static(self._label_text(), classes="message-label")
        yield self._label
        self._body = self._make_body()
        yield self._body

    def on_mount(self) -> None:
        if self.role == "user":
            self.add_class("-user")
        else:
            self.add_class("-assistant")
        self._sync_status_style()

    async def set_body(self, content: str) -> None:
        self.content = content
        if self._body is not None:
            update_result = self._body.update(self._message_text())
            if self.render_markdown and update_result is not None:
                await update_result

    def set_status(self, status: str | None) -> None:
        self.status = status
        self._sync_status_style()
        if self._label is not None:
            self._label.update(self._label_text())

    async def set_render_markdown(self, render_markdown: bool) -> None:
        if self.render_markdown == render_markdown:
            return
        self.render_markdown = render_markdown
        if self._body is not None:
            await self._body.remove()
        self._body = self._make_body()
        await self.mount(self._body)

    def _make_body(self) -> Static | Markdown:
        if (
            self.role == "assistant"
            and self.render_markdown
            and _can_render_assistant_markdown(self.content)
        ):
            return Markdown(self._message_text(), classes="message-body")
        return Static(self._message_text(), classes="message-body")

    def _message_text(self) -> str:
        return _bubble_body(self.content)

    def _label_text(self) -> str:
        role_label = "你" if self.role == "user" else "助手"
        return f"{role_label}  {self.status}" if self.status else role_label

    def _sync_status_style(self) -> None:
        status_class = _status_class(self.status)
        self.set_class(status_class == "error", "-status-error")
        self.set_class(status_class == "warning", "-status-warning")
        self.set_class(status_class == "active", "-status-active")
        self.set_class(status_class == "muted", "-status-muted")


class MessageArea(VerticalScroll):
    """对话区：每条消息渲染成一个消息块。

    一问一答的关键在底部那个实时助手块(_live)：
    - 用户发完消息后先挂一个助手块，正文显示"接口请求中..."等状态；
    - 流式正文到达后只更新这一个块的正文，不重建整页，避免每个分片都重排闪烁；
    - 一轮结束时把它"定格"(finalize_live)留在原地，下次切换会话再从库里整体重建。
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._live: MessageBubble | None = None

    async def show_messages(self, messages: list[Message]) -> None:
        # 整体重建历史消息块；这会顺带移除上一轮残留的实时助手块。
        await self.remove_children()
        self._live = None
        if messages:
            await self.mount_all(
                [
                    MessageBubble(
                        m.role,
                        m.content,
                        render_markdown=(
                            m.role == "assistant"
                            and _can_render_assistant_markdown(m.content)
                        ),
                    )
                    for m in messages
                ]
            )
        else:
            await self.mount(Static("输入消息开始对话，或输入 /help 查看命令。", id="empty-hint"))
        self.scroll_end(animate=False)

    async def append_message(self, role: str, content: str) -> None:
        """追加一条新消息。

        发消息主链路只需要把刚入库的用户消息挂到末尾，不应该重建整页历史；
        切换会话、重生成这类低频路径继续走 show_messages。
        """
        for child in list(self.children):
            if child.id == "empty-hint":
                await child.remove()
        await self.mount(
            MessageBubble(
                role,
                content,
                render_markdown=(
                    role == "assistant" and _can_render_assistant_markdown(content)
                ),
            )
        )
        self.scroll_end(animate=False)

    async def start_live_assistant(self, status: str) -> None:
        """挂出底部的实时助手块，正文先放等待状态文字。"""
        if self._live is not None:
            await self._live.remove()
        self._live = MessageBubble("assistant", status)
        await self.mount(self._live)
        self.scroll_end(animate=False)

    async def set_live_status(self, status: str) -> None:
        """更新等待状态（如"接口请求中..."），此时还没有正文。"""
        if self._live is not None:
            self._live.set_status(None)
            await self._live.set_body(status)
            self.scroll_end(animate=False)

    async def update_live_stream(self, text: str) -> None:
        """流式正文到达时刷新实时助手块正文，并标出"生成中..."。"""
        if self._live is not None:
            await self._live.set_body(text)
            self._live.set_status("生成中...")
            self.scroll_end(animate=False)

    async def finalize_live(self, final_text: str, subtitle: str | None = None) -> None:
        """一轮结束：把实时助手块定格成最终内容并松开引用，留在页面上。"""
        if self._live is not None:
            await self._live.set_body(final_text)
            if self._live.role == "assistant":
                await self._live.set_render_markdown(
                    subtitle is None and _can_render_assistant_markdown(final_text)
                )
            self._live.set_status(subtitle)
            self._live = None


def _bubble_body(content: str) -> str:
    return content.rstrip() if content.strip() else "…"


def _can_render_assistant_markdown(content: str) -> bool:
    return not content.lstrip().startswith(("出错：", "未知的服务商："))


def _status_class(status: str | None) -> str | None:
    if status in {"出错", "已断线"}:
        return "error"
    if status == "已停止":
        return "warning"
    if status == "生成中...":
        return "active"
    if status == "空回复":
        return "muted"
    return None
