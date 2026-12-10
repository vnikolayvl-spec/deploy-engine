#!/usr/bin/env python3
"""
Модальное окно подтверждения безопасности скриптов хуков (pre/post install/uninstall) в Textual TUI.
Отображает найденные команды удаления (rm / find -delete / rmtree) до запуска транзакции.
"""
from typing import Any, Dict, List
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Label

from lib.lifecycle.hook_script_auditor import HookScriptAuditor
from lib.utils import dispatch_localized_binding


class HookAuditModal(ModalScreen):
    """Модальное окно подтверждения хуков, содержащих команды удаления, с поддержкой русских хоткеев."""

    BINDINGS = [
        ("escape", "cancel", "Отмена"),
        ("n", "cancel", "Отмена"),
        ("y", "approve", "Продолжить"),
    ]

    def __init__(self, findings: List[Dict[str, Any]]):
        super().__init__()
        self.findings = list(findings or [])

    def compose(self) -> ComposeResult:
        with Vertical(id="hook_audit_dialog"):
            yield Label(
                f"❗ Аудит безопасности хуков: найдено команд удаления ({len(self.findings)} шт.)",
                id="hook_audit_title",
            )
            yield Label(
                "🔒 Во время выполнения хуков будет активна защитная PATH-обёртка rm "
                "(логирование и блокировка системных каталогов).",
                id="hook_audit_subtitle",
            )
            with VerticalScroll(id="hook_audit_scroll"):
                for line in HookScriptAuditor.format_findings_lines(self.findings):
                    yield Label(line, classes="hook_audit_item")
            with Horizontal(id="hook_audit_buttons"):
                yield Button("✅ Продолжить под защитой [y]", variant="warning", id="btn_hook_approve")
                yield Button("✖ Отмена [n/Esc]", variant="error", id="btn_hook_cancel")

    def on_key(self, event) -> None:
        dispatch_localized_binding(self, event)

    def action_approve(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn_hook_approve":
            self.dismiss(True)
        elif event.button.id == "btn_hook_cancel":
            self.dismiss(False)
