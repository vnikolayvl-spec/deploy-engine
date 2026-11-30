"""Сервис инспекции (--show) и редактирования пресетов .env для веб-модуля Deploy Engine."""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from engine_bridge import EngineBridge
from lib.env.env_config_editor import EnvConfigEditor
from lib.env.env_generator import EnvGenerator
from lib.env.env_inspector import EnvInspector
from lib.env.env_parser import EnvParser
from lib.env.secret_masker import SecretMasker


class EnvWebService:
    """Объединяет EnvInspector (--show), разбор формы .env и безопасное сохранение пресетов."""

    def __init__(self, bridge: EngineBridge) -> None:
        self.bridge = bridge
        self.parser = EnvParser()
        self.masker = SecretMasker()

    def inspect_env(
        self,
        pkg_key: str,
        reveal: bool = False,
        preset: bool = False,
        sandbox: bool = False,
        sandbox_os: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Возвращает развернутую таблицу .env (аналог deploy-engine config <pkg> --show)."""
        clean = self.bridge.validate_id(pkg_key, "пакет")
        eng = self.bridge.create_engine(sandbox=sandbox, sandbox_os=sandbox_os)
        report = EnvInspector(eng).inspect(clean, reveal=bool(reveal), preset=bool(preset))
        if not report:
            raise ValueError(f"Пакет '{clean}' не найден или не имеет .env конфигурации.")
        return report

    @staticmethod
    def _resolve_paths(eng: Any, pkg_key: str) -> Dict[str, Any]:
        editor = EnvConfigEditor(eng)
        canonical, src_path, dest_path, preset_path = editor._resolve_env_paths(pkg_key)
        if not canonical:
            raise ValueError(f"Пакет '{pkg_key}' не найден в реестре и в состоянии системы.")
        src_ok = bool(src_path and editor._safe_isfile(src_path) is True)
        sys_ok = bool(dest_path and editor._safe_isfile(dest_path) is True)
        pre_ok = bool(preset_path and editor._safe_isfile(preset_path) is True)
        template_path = src_path if src_ok else (dest_path if sys_ok else (preset_path if pre_ok else None))
        template_src = "manifest" if src_ok else ("system" if sys_ok else ("preset" if pre_ok else ""))
        return {
            "pkg_name": canonical,
            "src_path": src_path if src_ok else None,
            "dest_path": dest_path or "",
            "preset_path": preset_path or "",
            "template_path": template_path,
            "template_source": template_src,
            "preset_exists": pre_ok,
            "system_exists": sys_ok,
        }

    def get_env_form(
        self,
        pkg_key: str,
        reveal: bool = False,
        sandbox: bool = False,
        sandbox_os: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Возвращает структурированную форму редактирования .env пакета (шаблон, системный или пресет)."""
        clean = self.bridge.validate_id(pkg_key, "пакет")
        eng = self.bridge.create_engine(sandbox=sandbox, sandbox_os=sandbox_os)
        info = self._resolve_paths(eng, clean)
        pkg_name = info["pkg_name"]
        template_path = info["template_path"]
        preset_path = info["preset_path"]
        dest_path = info["dest_path"]
        preset_exists = info["preset_exists"]
        system_exists = info["system_exists"]

        if not template_path:
            return {
                "package": pkg_name, "has_env": False, "fields": [],
                "preset_exists": False, "system_exists": False, "needs_confirmation": False,
            }

        _, tmpl_lines = self.parser.parse_file(template_path)
        preset_kv, preset_lines = self.parser.parse_file(preset_path) if preset_exists else ({}, [])
        sys_kv, sys_lines = self.parser.parse_file(dest_path) if system_exists else ({}, [])
        skipped_in_preset = {it["key"] for it in preset_lines if it["type"] == "pair" and it.get("is_skipped")}
        skipped_in_sys = {it["key"] for it in sys_lines if it["type"] == "pair" and it.get("is_skipped")}

        fields: List[Dict[str, Any]] = []
        pending_comments: List[str] = []
        for item in tmpl_lines:
            itype = item.get("type")
            if itype == "comment":
                txt = str(item.get("raw", "")).strip().lstrip("#").strip()
                if txt and not txt.startswith("===") and not txt.startswith("---"):
                    pending_comments.append(txt)
                continue
            if itype != "pair":
                pending_comments.clear()
                continue

            key = item["key"]
            tmpl_val = item.get("value", "")
            has_prompt, prompt_label, prompt_default = self.parser.extract_prompt_info(tmpl_val)
            is_secret = self.masker.is_sensitive(key)

            if key in skipped_in_preset or key in skipped_in_sys:
                cur_val = EnvParser.SKIP_MARKER
            elif key in preset_kv:
                cur_val = preset_kv[key]
            elif key in sys_kv:
                cur_val = sys_kv[key]
            elif has_prompt:
                cur_val = prompt_default
            else:
                cur_val = tmpl_val

            is_auto = EnvParser.is_auto_value(cur_val)
            is_gen = EnvGenerator.is_gen_marker(cur_val)
            is_skip = EnvGenerator.is_skip_value(cur_val)
            masked_val = (
                self.masker.mask_value(key, cur_val)
                if (is_secret and not reveal and cur_val and not is_auto and not is_gen and not is_skip)
                else cur_val
            )
            inline_c = str(item.get("inline_comment") or "").lstrip("#").strip()
            fields.append({
                "key": key,
                "value": cur_val if reveal or not is_secret or is_auto or is_gen or is_skip else "",
                "masked_preview": masked_val,
                "has_existing_value": bool(cur_val),
                "default": prompt_default if has_prompt else tmpl_val,
                "prompt_label": prompt_label if has_prompt else "",
                "required": bool(has_prompt and not prompt_default),
                "comment": inline_c or " ".join(pending_comments),
                "is_auto": is_auto,
                "is_gen": is_gen,
                "is_skip": is_skip,
                "is_secret": is_secret,
            })
            pending_comments.clear()

        return {
            "package": pkg_name,
            "unit": os.path.basename(template_path),
            "template_source": info["template_source"],
            "has_env": True,
            "preset_path": preset_path,
            "system_path": dest_path,
            "preset_exists": preset_exists,
            "system_exists": system_exists,
            "needs_confirmation": eng.env_manager.needs_env_confirmation(pkg_name, template_path),
            "fields": fields,
        }

    def save_env_preset(
        self,
        pkg_key: str,
        values: Dict[str, Any],
        apply_system: bool = False,
        sandbox: bool = False,
        sandbox_os: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Валидирует и сохраняет пресет .env (0600); при apply_system применяет изменения в системный .env."""
        clean = self.bridge.validate_id(pkg_key, "пакет")
        if not isinstance(values, dict):
            raise ValueError("Поле values должно быть объектом ключ-значение.")
        eng = self.bridge.create_engine(sandbox=sandbox, sandbox_os=sandbox_os)
        info = self._resolve_paths(eng, clean)
        pkg_name = info["pkg_name"]
        template_path = info["template_path"]
        dest_path = info["dest_path"]
        preset_path = info["preset_path"]
        if not template_path:
            raise ValueError(f"У пакета '{pkg_name}' не найден шаблон или системный файл .env.")

        existing_preset, _ = self.parser.parse_file(preset_path) if info["preset_exists"] else ({}, [])
        existing_sys, _ = self.parser.parse_file(dest_path) if info["system_exists"] else ({}, [])
        _, tmpl_lines = self.parser.parse_file(template_path)
        valid_keys = {it["key"] for it in tmpl_lines if it["type"] == "pair"}

        merged: Dict[str, str] = {}
        missing_required: List[str] = []
        for item in tmpl_lines:
            if item["type"] != "pair":
                continue
            k = item["key"]
            raw_in = values.get(k)
            val = "" if raw_in is None else str(raw_in).strip()
            if not val and self.masker.is_sensitive(k):
                val = existing_preset.get(k) or existing_sys.get(k) or ""
            has_prompt, _, prompt_default = self.parser.extract_prompt_info(item.get("value", ""))
            if has_prompt and not prompt_default and not val:
                missing_required.append(k)
            merged[k] = val

        for k, v in values.items():
            if k not in valid_keys and isinstance(k, str) and k.replace("_", "").isalnum():
                merged[k] = str(v).strip()

        if missing_required:
            raise ValueError(f"Заполните обязательные параметры (или укажите #SKIP#): {', '.join(missing_required)}")

        warning: Optional[str] = None
        applied_path = ""
        if apply_system and dest_path:
            saved_preset, warning = eng.env_manager.apply_preset_to_system_env(pkg_name, template_path, dest_path, merged)
            if not warning:
                applied_path = dest_path
        else:
            saved_preset = eng.env_manager.save_local_preset(pkg_name, template_path, merged)

        return {
            "package": pkg_name,
            "preset_path": saved_preset,
            "applied_system": bool(apply_system and not warning and applied_path),
            "system_path": applied_path,
            "warning": warning,
            "needs_confirmation": eng.env_manager.needs_env_confirmation(pkg_name, template_path),
        }
