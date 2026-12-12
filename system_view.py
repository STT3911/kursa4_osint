"""Read-only hardware diagnostics plus explicit SQLite maintenance actions."""
from __future__ import annotations

import platform
import shutil
import subprocess
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import streamlit as st

import database
from config import env_first
from maintenance import MaintenanceQueue, backups


def hardware():
    info = {"Python": platform.python_version()}
    try:
        import psutil
        ram = psutil.virtual_memory()
        info["RAM · система"] = f"{(ram.total-ram.available)/2**30:.1f} / {ram.total/2**30:.1f} ГиБ"
        info["RAM · процесс"] = f"{psutil.Process().memory_info().rss / 2**20:.0f} МиБ"
    except (ImportError, OSError):
        info["RAM"] = "Нет данных"
    info["GPU"] = "Сведения NVIDIA недоступны"
    exe = shutil.which("nvidia-smi")
    if exe:
        try:
            result = subprocess.run([exe, "--query-gpu=name,memory.used,memory.total,utilization.gpu",
                                     "--format=csv,noheader,nounits"], timeout=4, check=True,
                                    capture_output=True, text=True)
            gpu, used, total, busy = result.stdout.splitlines()[0].split(", ")
            info["GPU"] = f"{gpu} · {busy}%"
            info["VRAM · система"] = f"{used} / {total} МиБ"
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            pass
    for package in ("scikit-learn", "streamlit", "reportlab", "torch", "transformers", "bitsandbytes", "telethon"):
        try:
            info[package] = version(package)
        except PackageNotFoundError:
            info[package] = "Не установлен"
    return info


def history(user_id=None):
    rows = database.recent_changes(user_id)
    if rows:
        st.dataframe([{"№": r["id"], "UTC": r["created_at"], "Действие": r["event"],
                       "Изменения": r["detail"]} for r in rows], hide_index=True, width="stretch")
    else:
        st.caption("После включения журнала событий пока нет.")


def render_system(demo=False):
    st.header("Диагностика")
    st.button("Обновить показатели")
    info = hardware()
    if demo:
        info["SQLite"] = "Изолирована"
        info["Qwen"] = "Только сохранённые результаты"
    else:
        info["SQLite"] = "Открыта" if database.DB_READY else "Недоступна"
        root = Path(env_first("QWEN_MODEL") or "models/qwen3-8b")
        info["Qwen"] = ("Найдены файлы весов" if (root / "config.json").is_file()
                        and any(root.glob("*.safetensors")) else "Локальные веса не обнаружены")
        info["Telegram"] = ("Настройки найдены" if env_first("TELEGRAM_API_ID", "TG_API_ID")
                            and env_first("TELEGRAM_API_HASH", "TG_API_HASH") else "Нет настроек")
    st.dataframe([{"Компонент": k, "Состояние": v} for k, v in info.items()],
                 hide_index=True, width="stretch")
    st.caption("Проверка локальных файлов и пакетов. Вход в Telegram и загрузка весов не выполняются.")
    if demo or not database.DB_READY:
        return
    st.subheader("Обслуживание SQLite")
    st.caption("Копии содержат данные базы. Они сохраняются локально в local_backups. "
               "Восстановление создаёт отдельный файл recovered-*.db без перезаписи рабочей базы.")
    if "maintenance" not in st.session_state:
        st.session_state.maintenance = MaintenanceQueue()
    queue = st.session_state.maintenance

    def submit(action, filename=""):
        try:
            queue.submit(action, filename)
        except (ValueError, OSError, RuntimeError) as exc:
            st.error(f"Задание недоступно ({type(exc).__name__})")

    a, b = st.columns(2)
    if a.button("Проверить целостность"):
        submit("Проверка")
    if b.button("Создать резервную копию"):
        submit("Копия")
    copies = sorted(path.name for path in backups().glob("backup-*.db") if not path.is_symlink())
    if copies:
        chosen = st.selectbox("Резервная копия", copies)
        if st.button("Восстановить в отдельный файл"):
            submit("Восстановление", chosen)
    st.caption("Очередь текущего сеанса. Для обновления прогресса нажмите «Обновить показатели».")
    for key, job in reversed(list(queue.tasks.items())):
        state, value, message = queue.status(key)
        st.progress(value, text=f"{job['action']} · {state} · {message}")
        if state in ("В очереди", "В работе") and st.button("Отменить", key="cancel_" + key):
            queue.cancel(key)
            st.rerun()
        if state in ("Ошибка", "Отменено") and st.button("Повторить", key="retry_" + key):
            submit(job["action"], job["filename"])
            st.rerun()
    st.subheader("Последние 100 событий")
    history()
