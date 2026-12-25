"""
Data unit installer for persistent dynamic data (databases, state files).
"""
import os
import shutil
from typing import Optional
from lib.config import DATA_PREFIX, STATE_DIR
from lib.core.execution_context import ExecutionContext
from lib.installer.transaction_manager import TransactionManager


class DataUnitInstaller:
    """Безопасная установка динамических данных: никогда не перезаписывает существующие данные."""

    def __init__(
        self,
        context: Optional[ExecutionContext] = None,
        transaction_manager: Optional[TransactionManager] = None,
        provider=None,
    ):
        self.context = context or ExecutionContext()
        self.transaction_manager = transaction_manager or TransactionManager()
        self.provider = provider

    def get_data_dir(self, pkg_name: str) -> str:
        """Возвращает путь к каталогу данных пакета с учетом провайдера окружения."""
        state_dir = self.provider.get_paths()["state_dir"] if self.provider else STATE_DIR
        return os.path.join(state_dir, f"{DATA_PREFIX}{pkg_name}")

    def install_data_unit(
        self,
        src_path: str,
        dest_path: str,
        mode: int = 0o600,
        mode_explicit: bool = False,
    ) -> bool:
        """
        Устанавливает юнит типа data.
        Если целевой файл уже существует, сохраняет содержимое без перезаписи (при явном mode обновляет права).
        """
        dest_dir = os.path.dirname(dest_path)
        parent_dir_mode = 0o700 | (0o050 if (mode & 0o040) else 0) | (0o005 if (mode & 0o004) else 0)

        if self.context.dry_run:
            if os.path.exists(dest_path):
                self.context.log(f"🔎 [DRY-RUN] Данные: {dest_path} уже существует, сохраняется без изменений.")
            else:
                self.context.log(f"🔎 [DRY-RUN] Создание файла данных {dest_path} из {src_path} (mode {oct(mode)})")
            return True

        if not os.path.exists(dest_dir):
            os.makedirs(dest_dir, mode=parent_dir_mode, exist_ok=True)
            os.chmod(dest_dir, parent_dir_mode)
            self.transaction_manager.record_created_dir(dest_dir)
        elif mode_explicit and parent_dir_mode != 0o700:
            try:
                os.chmod(dest_dir, (os.stat(dest_dir).st_mode & 0o7777) | parent_dir_mode)
            except OSError:
                pass

        # Критическое правило: не перезаписывать существующие пользовательские данные/БД
        if os.path.exists(dest_path):
            if mode_explicit:
                target_mode = (mode | ((mode & 0o444) >> 2)) if os.path.isdir(dest_path) else mode
                try:
                    os.chmod(dest_path, target_mode)
                except OSError:
                    pass
            self.context.log(f"💾 Данные уже существуют: {dest_path} сохранен без изменений.")
            return True

        if os.path.exists(src_path):
            if os.path.isdir(src_path):
                shutil.copytree(src_path, dest_path, dirs_exist_ok=True)
                target_mode = mode | ((mode & 0o444) >> 2)
            else:
                shutil.copy2(src_path, dest_path)
                target_mode = mode
            os.chmod(dest_path, target_mode)
            self.transaction_manager.record_created_file(dest_path)
            self.context.log(f"💾 Инициализирован файл данных: {dest_path} (mode {oct(target_mode)})")
            return True
        else:
            # Если исходный файл не предоставлен, создаем пустой файл данных
            with open(dest_path, "a", encoding="utf-8"):
                pass
            os.chmod(dest_path, mode)
            self.transaction_manager.record_created_file(dest_path)
            self.context.log(f"💾 Создан пустой файл данных: {dest_path} (mode {oct(mode)})")
            return True

    def remove_data(self, pkg_name: str, purge: bool = False) -> None:
        """
        Удаляет каталог данных пакета только при purge=True с проверкой pkg_name на пустоту.
        При обычном uninstall данные сохраняются!
        """
        clean_pkg = (pkg_name or "").strip()
        if not clean_pkg or "/" in clean_pkg or clean_pkg in (".", "..") or "*" in clean_pkg:
            self.context.log("🛑 Пропуск удаления данных: пустое или некорректное имя пакета.")
            return

        data_dir = os.path.normpath(self.get_data_dir(clean_pkg))
        expected_tail = f"{DATA_PREFIX}{clean_pkg}"
        if os.path.basename(data_dir) != expected_tail or len([s for s in data_dir.strip("/").split("/") if s]) < 2:
            self.context.log(f"🛑 Заблокировано удаление некорректного пути данных: {data_dir}")
            return

        if not os.path.exists(data_dir):
            return

        if purge:
            if self.context.dry_run:
                self.context.log(f"🔎 [DRY-RUN][PURGE] Полное удаление каталога данных: {data_dir}")
                return
            self.context.log(f"🔥 [PURGE] Полное удаление каталога данных: {data_dir}")
            shutil.rmtree(data_dir, ignore_errors=True)
        else:
            self.context.log(f"💾 Каталог данных сохранен: {data_dir} (для удаления используйте --purge)")
