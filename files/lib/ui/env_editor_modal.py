#!/usr/bin/env python3
"""
Модальное окно редактирования всех переменных окружения (.env) пакета в TUI.
Сохраняет пресеты во внутреннее хранилище (<LOCAL_ENV_DIR>/<pkg>.env), не изменяя файлы в репозитории.
Для уже установленного пакета предлагает дополнительно применить изменения в системный .env.
"""
import os
from typing import Dict, List
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label
from lib.env.env_generator import EnvGenerator
from lib.env.env_reload_service import EnvReloadService


class EnvEditorModal(ModalScreen):
    """Интерактивное модальное окно для заполнения переменных .env, генерации #GEN# и применения в службу."""

    BINDINGS = [
        ("escape", "cancel", "Отмена"),
    ]

    def __init__(self, engine, pkg_name: str, unit_name: str, src_path: str, dest_path: str):
        super().__init__()
        self.engine = engine
        self.pkg_name = pkg_name
        self.unit_name = unit_name
        self.src_path = src_path
        self.dest_path = dest_path
        self.preset_path = self.engine.env_manager.get_local_preset_path(pkg_name)
        self.can_apply_system = self._detect_installed_or_system_env()
        self.entries: List[Dict] = self.engine.env_manager.parser.parse_editable_entries(
            self.src_path,
            override_paths=[self.dest_path, self.preset_path],
        )
        self.gen_markers: Dict[int, str] = {
            idx: str(e.get("default_value") or e.get("value") or "#GEN#").strip()
            for idx, e in enumerate(self.entries)
            if e.get("is_gen") or EnvGenerator.is_gen_marker(e.get("value")) or EnvGenerator.is_gen_marker(e.get("default_value"))
        }

    def _detect_installed_or_system_env(self) -> bool:
        """Возвращает True, если пакет уже установлен или системный .env уже существует."""
        if getattr(self.engine, "state_repo", None) and self.engine.state_repo.get_installed_package(self.pkg_name):
            return True
        try:
            return bool(self.dest_path and os.path.isfile(self.dest_path))
        except PermissionError:
            return True
        except OSError:
            return False

    def compose(self) -> ComposeResult:
        with Vertical(id="env_modal_dialog"):
            yield Label(
                f"🔐 Настройка переменных окружения: {self.pkg_name} ({self.unit_name})",
                id="env_modal_title",
            )
            subtitle = f"📁 Внутренний пресет: {self.preset_path} (репозиторий не изменяется)"
            if self.can_apply_system:
                subtitle += f"\n🔐 Системный .env: {self.dest_path}"
            yield Label(subtitle, id="env_modal_subtitle")
            with VerticalScroll(id="env_modal_scroll"):
                if not self.entries:
                    yield Label("В файле .env не обнаружено переменных для настройки.")
                for idx, entry in enumerate(self.entries):
                    key = entry["key"]
                    req = entry.get("required_prompt", False)
                    has_p = entry.get("has_prompt", False)
                    is_auto = entry.get("is_auto", False)
                    gen_marker = self.gen_markers.get(idx)
                    is_pkg_gen = bool(gen_marker and EnvGenerator.is_pkg_gen_marker(gen_marker))
                    notice = entry.get("notice") or ""
                    if req:
                        badge = " [❗ ОБЯЗАТЕЛЬНО]"
                    elif is_pkg_gen:
                        badge = " [ГЕНЕРАЦИЯ ПАКЕТА]"
                    elif gen_marker:
                        badge = " [ГЕНЕРАЦИЯ]"
                    elif is_auto:
                        badge = " [АВТО]"
                    elif has_p:
                        badge = " [PROMPT]"
                    else:
                        badge = ""
                    desc_text = f" ({notice})" if notice else ""
                    with Horizontal(classes="env_compact_row"):
                        yield Label(
                            f"{key}{badge}{desc_text}",
                            classes="env_compact_label_req" if req else "env_compact_label",
                        )
                        yield Input(
                            value=str(entry.get("value", "")),
                            placeholder=str("#AUTO# — автоопределение" if is_auto else (entry.get("default_value") or notice or "Введите значение...")),
                            id=f"env_input_{idx}",
                            classes="env_compact_input_gen" if gen_marker else "env_compact_input",
                        )
                        if gen_marker:
                            yield Button(
                                "🔄",
                                variant="default",
                                id=f"btn_env_gen_{idx}",
                                classes="btn_env_gen",
                                disabled=is_pkg_gen,
                            )
            with Horizontal(id="env_modal_buttons"):
                yield Button("💾 Сохранить пресет", variant="success", id="btn_env_save")
                if self.can_apply_system:
                    yield Button("🚀 Применить .env и обновить службу", variant="primary", id="btn_env_save_apply")
                yield Button("Отмена (Esc)", variant="default", id="btn_env_cancel")

    def on_mount(self) -> None:
        self._validate_required_inputs()

    def _collect_values(self) -> Dict[str, str]:
        values: Dict[str, str] = {}
        for idx, entry in enumerate(self.entries):
            inp = self.query_one(f"#env_input_{idx}", Input)
            values[entry["key"]] = inp.value.strip()
        return values

    def _validate_required_inputs(self) -> bool:
        if not self.is_mounted:
            return True
        missing = False
        for idx, entry in enumerate(self.entries):
            if entry.get("required_prompt"):
                inp = self.query_one(f"#env_input_{idx}", Input)
                if not inp.value.strip():
                    missing = True
                    break
        self.query_one("#btn_env_save", Button).disabled = missing
        if self.can_apply_system:
            try:
                self.query_one("#btn_env_save_apply", Button).disabled = missing
            except Exception:
                pass
        return not missing

    def on_input_changed(self, _event: Input.Changed) -> None:
        self._validate_required_inputs()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id.startswith("btn_env_gen_"):
            try:
                idx = int(btn_id[len("btn_env_gen_") :])
                marker = self.gen_markers.get(idx, "#GEN#")
                new_val, ok = EnvGenerator.resolve_marker(marker)
                if ok:
                    self.query_one(f"#env_input_{idx}", Input).value = new_val
            except Exception:
                pass
            return
        if btn_id == "btn_env_cancel":
            self.dismiss(None)
        elif btn_id == "btn_env_save":
            if not self._validate_required_inputs():
                return
            saved_path = self.engine.env_manager.save_local_preset(self.pkg_name, self.src_path, self._collect_values())
            self.dismiss({"preset_path": saved_path, "applied_system": False, "warning": None})
        elif btn_id == "btn_env_save_apply":
            if not self._validate_required_inputs():
                return
            reload_svc = EnvReloadService(self.engine)
            env_mode, _ = reload_svc._resolve_env_mode(self.pkg_name, self.dest_path)
            saved_path, warn = self.engine.env_manager.apply_preset_to_system_env(
                self.pkg_name, self.src_path, self.dest_path, self._collect_values(), mode=env_mode
            )
            reload_msg = None
            if warn is None:
                res = reload_svc.trigger_on_env_change(self.pkg_name, dest_env_path=self.dest_path)
                reload_msg = res.get("message")
                if hasattr(self.engine, "event_bus") and self.engine.event_bus:
                    self.engine.event_bus.emit_lifecycle(
                        "pkg.env_changed", self.pkg_name, payload={"package": self.pkg_name, "env_path": self.dest_path}
                    )
            self.dismiss({
                "preset_path": saved_path,
                "applied_system": warn is None,
                "warning": warn,
                "reload_message": reload_msg,
            })
