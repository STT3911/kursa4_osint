from __future__ import annotations

import asyncio
import sqlite3
from html import escape
from tempfile import TemporaryDirectory
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.express as px
import streamlit as st

import database
from maigret_integration import is_maigret_available, process_maigret_check
from spiderfoot_integration import is_spiderfoot_available, process_spiderfoot_check
from local_identity_review import add_github_candidate, process_qwen_review, format_review as format_model_review
from nlp_search_engine import NLPSearchEngine
from sherlock_integration import is_sherlock_available, process_username_check
from telegram_service import TelegramCollector
from config import env_first
from link_graph import get_link_analysis
from pdf_report import anonymous_pdf, profile_pdf
from system_view import render_system, history
from lab_view import render_lab
from presentation import (demo_graph, pdf_download, render_demo, render_experiments, render_graph,
                          render_holdout, render_link_check)

PAGE_OPTIONS = [
    "Главная",
    "Сбор данных",
    "OSINT-анализ",
    "NLP-поиск",
    "Карточка профиля",
    "Граф связей",
    "Эксперименты",
    "Лаборатория моделей",
    "Диагностика",
    "Экспорт и отчеты",
]

def configure_page() -> None:
    st.set_page_config(
        page_title="OSINT | Аналитическая панель",
        layout="wide",
        initial_sidebar_state="auto",
    )
    st.html(Path(__file__).with_name("dashboard.css"))

def invalidate_views() -> None:
    st.cache_data.clear()
    get_search_engine().invalidate()

def format_exposure(value: str) -> str:
    mapping = {"high": "высокий", "medium": "средний", "low": "низкий"}
    return mapping.get(value or "", value or "-")

def format_confidence(value: str) -> str:
    mapping = {"insufficient_evidence": "недостаточно данных", "probable": "высокий балл сходства", "weak": "средний балл сходства", "unverified": "низкий балл сходства"}
    return mapping.get(value or "", value or "-")

def format_review(value: str) -> str:
    mapping = {"pending": "ожидает проверки", "confirmed": "подтверждено вручную", "rejected": "отклонено"}
    return mapping.get(value or "", value or "-")

def exposure_badge(value: str) -> str:
    label = format_exposure(value)
    return f"<span class='badge badge-exposure-{escape(value)}'>{escape(label)}</span>"

def confidence_badge(value: str) -> str:
    label = format_confidence(value)
    return f"<span class='badge badge-confidence-{escape(value)}'>{escape(label)}</span>"

def review_badge(value: str) -> str:
    label = format_review(value)
    return f"<span class='badge badge-review-{escape(value)}'>{escape(label)}</span>"

def dataframe_from_rows(rows: list[dict[str, Any]]) -> pd.DataFrame:
    return pd.DataFrame(rows) if rows else pd.DataFrame()

def local_photo_path(photo_path: str) -> str | None:
    if not photo_path:
        return None
    absolute = (Path(__file__).resolve().parent / photo_path).resolve()
    if not absolute.exists():
        return None
    return str(absolute)

def build_osint_breakdown(profile: dict[str, Any]) -> list[str]:
    bio_length = int(profile.get("bio_length") or 0)
    return [
        f"Username найден: +{profile.get('username_points', 0)}",
        f"Bio заполнено: +{profile.get('bio_points', 0)}",
        f"Информативность bio ({bio_length} символов): +{profile.get('bio_depth_points', 0)}",
        f"Аватар сохранен: +{profile.get('photo_points', 0)}",
        f"Связи с Telegram-группами ({profile.get('group_count', 0)}): +{profile.get('group_points', 0)}",
        f"Площадки ({profile.get('site_count', 0)}): +{profile.get('social_points', 0)}",
        f"Итог: {profile.get('osint_score', 0)}/100, уровень: {format_exposure(str(profile.get('exposure_level') or ''))}",
    ]

@st.cache_resource
def get_search_engine() -> NLPSearchEngine:
    return NLPSearchEngine()

@st.cache_data
def load_dashboard_stats() -> dict[str, Any]:
    database.init_db()
    return database.get_dashboard_stats()

@st.cache_data
def load_analytics_snapshot() -> dict[str, Any]:
    database.init_db()
    return database.get_analytics_snapshot()

@st.cache_data
def load_osint_snapshot() -> dict[str, Any]:
    database.init_db()
    return database.get_osint_analysis_snapshot()

@st.cache_data
def load_profile_index(limit: int = 5000) -> list[dict[str, Any]]:
    database.init_db()
    return database.list_profiles_summary(limit=limit)

@st.cache_data
def load_profile_card(user_id: int) -> dict[str, Any]:
    database.init_db()
    return database.get_profile_card(user_id)

def render_brand(demo: bool) -> None:
    with st.sidebar:
        st.html("""<div class="brand">
            <span class="brand-mark" aria-hidden="true"></span><div><strong>OSINT</strong><small>Анализ профилей</small></div></div>""")
        st.caption("Демонстрационный режим" if demo else "Рабочая база · SQLite")


def render_metric_card(label: str, value: str, note: str) -> None:
    st.markdown(
        f"""
        <div class="metric-card">
            <div class="metric-label">{label}</div>
            <div class="metric-value">{value}</div>
            <div class="metric-note">{note}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

def style_console_figure(fig, height: int = 340, showlegend: bool | None = None):
    layout_args: dict[str, Any] = {
        "height": height,
        "paper_bgcolor": "rgba(0,0,0,0)",
        "plot_bgcolor": "#0d151c",
        "font": {"color": "#e7f2f3", "family": "Segoe UI, Arial, sans-serif"},
        "margin": dict(l=10, r=10, t=10, b=10),
        "xaxis": {
            "gridcolor": "#263846",
            "zerolinecolor": "#263846",
            "linecolor": "#263846",
            "tickfont": {"color": "#c4d5da"},
            "title_font": {"color": "#e7f2f3"},
        },
        "yaxis": {
            "gridcolor": "#263846",
            "zerolinecolor": "#263846",
            "linecolor": "#263846",
            "tickfont": {"color": "#c4d5da"},
            "title_font": {"color": "#e7f2f3"},
        },
        "legend": {"font": {"color": "#c4d5da"}},
    }
    if showlegend is not None:
        layout_args["showlegend"] = showlegend
    fig.update_layout(**layout_args)
    return fig

def open_profile(user_id: int) -> None:
    st.session_state["selected_profile_id"] = int(user_id)
    st.session_state["pending_nav_page"] = "Карточка профиля"

def show_enrichment_result(result: dict[str, Any]) -> None:
    status = result.get("status")
    message = str(result.get("message") or "Проверка завершена.")
    if status == "done":
        st.success(message)
    elif status == "skipped":
        st.warning(message)
    else:
        st.error(message)

def show_enrichment_flash() -> None:
    flash = st.session_state.pop("enrichment_flash", None)
    if isinstance(flash, dict):
        show_enrichment_result(flash)

def run_maigret_enrichment(user_id: int, username: str) -> None:
    with st.spinner("Выполняется Maigret-обогащение..."):
        result = process_maigret_check(user_id, username)
        invalidate_views()
        st.session_state["enrichment_flash"] = result

def render_sidebar() -> str:
    with st.sidebar:
        if "nav_page" not in st.session_state:
            st.session_state["nav_page"] = "Главная"
        pending_nav_page = st.session_state.pop("pending_nav_page", None)
        if pending_nav_page in PAGE_OPTIONS:
            st.session_state["nav_page"] = pending_nav_page
        selected_page = st.radio(
            "Раздел",
            PAGE_OPTIONS,
            key="nav_page", label_visibility="collapsed",
        )
        st.markdown("---")
        st.caption("Данные хранятся локально")
        return selected_page

def render_main_page() -> None:
    st.header("Обзор базы")
    stats = load_dashboard_stats()
    analytics = load_analytics_snapshot()
    osint_snapshot = load_osint_snapshot()
    totals = analytics["totals"]

    cols = st.columns(4)
    with cols[0]:
        render_metric_card("Профили", str(totals.get("profiles", 0)), "Всего профилей в базе")
    with cols[1]:
        render_metric_card("С описанием", str(totals.get("with_bio", 0)), "Профили с описанием")
    with cols[2]:
        completed_tools = (
            int(stats.get("completed_checks", 0) or 0)
            + int(stats.get("completed_snoop_checks", 0) or 0)
            + int(stats.get("completed_maigret_checks", 0) or 0)
        )
        render_metric_card("Проверки", str(completed_tools), "Проверок завершено")
    with cols[3]:
        render_metric_card("Внешние аккаунты", str(stats.get("social_accounts", 0)), "Связей с площадками")

    sherlock_status = "доступен" if is_sherlock_available() else "не установлен"
    maigret_status = "доступен" if is_maigret_available() else "не установлен"
    st.markdown(
        "<div class='section-card'>"
        f"<strong>Состояние инструментов:</strong> Sherlock: {sherlock_status}; Maigret: {maigret_status}"
        "</div>",
        unsafe_allow_html=True,
    )

    chart_cols = st.columns(3)
    with chart_cols[0]:
        df = dataframe_from_rows(analytics["top_groups"])
        st.markdown("### Топ Telegram-групп")
        if not df.empty:
            fig = px.bar(
                df.head(8),
                x="count_value",
                y="group_name",
                orientation="h",
                color="count_value",
                color_continuous_scale=["#14212b", "#46f0a7"],
                labels={"count_value": "профили", "group_name": "группа"},
            )
            style_console_figure(fig)
            fig.update_layout(coloraxis_showscale=False)
            st.plotly_chart(fig, width="stretch")
        else:
            st.info("Нет данных по группам.")
    with chart_cols[1]:
        levels = analytics["exposure_levels"]
        df = pd.DataFrame({"Уровень": [format_exposure(k) for k in levels], "Количество": list(levels.values())})
        st.markdown("### Уровни цифрового следа")
        fig = px.bar(
            df,
            x="Уровень",
            y="Количество",
            color="Уровень",
            color_discrete_sequence=["#46f0a7", "#ffc857", "#ff6b6b"],
        )
        style_console_figure(fig, showlegend=False)
        st.plotly_chart(fig, width="stretch")
    with chart_cols[2]:
        df = dataframe_from_rows(analytics.get("confidence_levels", []))
        st.markdown("### Уровни рейтинга сходства")
        if not df.empty:
            df["label"] = df["label"].map(format_confidence)
            fig = px.pie(
                df,
                names="label",
                values="count_value",
                hole=0.55,
                color="label",
                color_discrete_sequence=["#46f0a7", "#ffc857", "#ff6b6b"],
                labels={"label": "уровень", "count_value": "аккаунты"},
            )
            style_console_figure(fig, showlegend=True)
            st.plotly_chart(fig, width="stretch")
        else:
            st.info("Сначала выполните Sherlock-проверки.")

    st.markdown("### Топ профилей по OSINT-оценке")
    for row in osint_snapshot["top_profiles"][:5]:
        username = f"@{row['username']}" if row.get("username") else "[скрыт]"
        with st.container():
            meta_cols = st.columns([5, 2])
            with meta_cols[0]:
                st.markdown(f"**{row.get('first_name') or 'Пользователь'}**  \n{username}")
                st.markdown(
                    exposure_badge(str(row.get("exposure_level") or ""))
                    + confidence_badge("probable" if int(row.get("probable_accounts_count") or 0) else "unverified"),
                    unsafe_allow_html=True,
                )
                st.caption(
                    f"OSINT: {row.get('osint_score', 0)} | групп: {row.get('group_count', 0)} | внешних аккаунтов: {row.get('account_count', 0)}"
                )
            with meta_cols[1]:
                if st.button("Открыть профиль", key=f"home-open-{row['user_id']}"):
                    open_profile(int(row["user_id"]))
                    st.rerun()

def render_collection_page() -> None:
    st.markdown("## Сбор данных из Telegram")
    mode = st.radio("Что собрать", ["Один профиль", "Группа"], horizontal=True)
    single = mode == "Один профиль"
    st.caption("Профиль сохранится в локальной базе. Внешние проверки можно запустить из карточки."
               if single else "После сбора группы будет обработана очередь Sherlock.")
    api_id = env_first("TELEGRAM_API_ID", "TG_API_ID")
    api_hash = env_first("TELEGRAM_API_HASH", "TG_API_HASH")
    session_name = env_first("TELEGRAM_SESSION") or "osint_session"
    if "--login" in sys.argv[1:]:
        from web_login import credentials
        api_id, api_hash, session_name = credentials()
    with st.form("collect_form"):
        if not (api_id and api_hash):
            st.info("Для первого входа запустите в терминале проекта python scripts/parser.py --web.")
            api_id = st.text_input("API ID", type="password")
            api_hash = st.text_input("API Hash", type="password")
        if single:
            target = st.text_input("Ссылка t.me, @ник или ID профиля", key="telegram_profile")
        else:
            target = st.text_input("Группа", key="telegram_group")
            limit_new_users = st.number_input("Лимит новых профилей", min_value=1, max_value=5000, value=100, step=10)
        submit = st.form_submit_button("Получить профиль" if single else "Запустить сбор")
    if submit:
        st.session_state.pop("collected_user_id", None)
    if submit and not target.strip().lstrip("@"):
        st.warning("Укажите профиль или группу Telegram.")
    elif submit and not (api_id.strip().isdecimal() and api_hash.strip()):
        st.warning("Укажите API ID и API Hash или войдите через терминал.")
    elif submit and single:
        collector = TelegramCollector(api_id=api_id, api_hash=api_hash, session_name=session_name)
        with st.spinner("Загружаем профиль Telegram…"):
            try:
                result = asyncio.run(collector.collect_profile(target.strip()))
            except Exception as exc:
                st.error(f"Не удалось получить профиль ({type(exc).__name__}). Проверьте адрес и вход в Telegram.")
            else:
                invalidate_views()
                st.session_state["collected_user_id"] = result["user_id"]
                st.success("Профиль сохранён в локальной базе.")
    elif submit:
        group_name = target
        log_placeholder = st.empty()
        progress_placeholder = st.empty()
        collector = TelegramCollector(api_id=api_id, api_hash=api_hash, session_name=session_name)
        logs: list[str] = []

        def callback(event: dict[str, Any]) -> None:
            event_type = str(event.get("type") or "")
            if event_type == "log":
                logs.append(str(event.get("message") or ""))
            elif event_type == "error":
                logs.append(f"ОШИБКА: {event.get('message')}")
            elif event_type == "completed":
                stats = event.get("stats") or {}
                logs.append(
                    "Сбор завершен: "
                    f"новых={stats.get('new_profiles', 0)} "
                    f"существующих={stats.get('existing_profiles', 0)} "
                    f"в очереди Sherlock={stats.get('queued_usernames', 0)}"
                )
            current_stats = database.get_dashboard_stats()
            progress_placeholder.info(
                "Профилей: {profiles} | в очереди Sherlock: {queued} | проверок завершено: {done}".format(
                    profiles=current_stats.get("profiles", 0),
                    queued=current_stats.get("queued_checks", 0),
                    done=current_stats.get("completed_checks", 0),
                )
            )
            log_placeholder.code("\n".join(logs[-50:]), language="text")

        with st.spinner("Сбор данных и обработка очереди Sherlock..."):
            try:
                asyncio.run(
                    collector.collect_group(
                        group_name=group_name.strip().lstrip("@"),
                        limit_new_users=int(limit_new_users),
                        event_callback=callback,
                    )
                )
                pending = database.list_pending_username_checks(limit=1000)
                for index, item in enumerate(pending, start=1):
                    result = process_username_check(int(item["user_id"]), str(item["username"]))
                    logs.append(f"[{index}/{len(pending)}] {result['message']}")
                    current_stats = database.get_dashboard_stats()
                    progress_placeholder.info(
                        f"Обработка Sherlock: {index}/{len(pending)} | найдено аккаунтов: {current_stats.get('social_accounts', 0)}"
                    )
                    log_placeholder.code("\n".join(logs[-50:]), language="text")
                invalidate_views()
                st.success("Сбор и обработка завершены.")
            except Exception as exc:
                st.error(f"Не удалось завершить сбор данных: {exc}")

    if single and st.session_state.get("collected_user_id") is not None:
        if st.button("Открыть собранный профиль"):
            open_profile(st.session_state["collected_user_id"])
            st.rerun()

    stats = load_dashboard_stats()
    cols = st.columns(4)
    cols[0].metric("Профилей", stats.get("profiles", 0))
    cols[1].metric("В очереди Sherlock", stats.get("queued_checks", 0))
    cols[2].metric("В очереди Maigret", stats.get("queued_maigret_checks", 0))
    cols[3].metric("Внешних аккаунтов", stats.get("social_accounts", 0))

def render_osint_page() -> None:
    st.markdown("## OSINT-анализ")
    show_enrichment_flash()
    snapshot = load_osint_snapshot()
    profiles = load_profile_index(limit=5000)

    col1, col2 = st.columns(2)
    with col1:
        exposure_filter = st.selectbox("Уровень цифрового следа", ["all", "high", "medium", "low"], format_func=lambda x: "любой" if x == "all" else format_exposure(x))
    with col2:
        min_sites = st.slider("Минимум внешних аккаунтов", min_value=0, max_value=20, value=0)

    filtered_profiles = []
    for row in profiles:
        if exposure_filter != "all" and row.get("exposure_level") != exposure_filter:
            continue
        if int(row.get("site_count") or 0) < min_sites:
            continue
        filtered_profiles.append(row)

    st.markdown("### Рейтинг профилей")
    rating_rows = []
    for row in filtered_profiles[:30]:
        rating_rows.append(
            {
                "user_id": row["user_id"],
                "Имя": row.get("first_name") or "",
                "Username": f"@{row['username']}" if row.get("username") else "[скрыт]",
                "OSINT": row.get("osint_score", 0),
                "Уровень": format_exposure(str(row.get("exposure_level") or "")),
                "Группы": row.get("group_count", 0),
                "Сайты": row.get("site_count", 0),
            }
        )
    st.dataframe(pd.DataFrame(rating_rows), width="stretch", hide_index=True)

    if filtered_profiles:
        chosen_user_id = st.selectbox(
            "Открыть профиль из рейтинга",
            [int(item["user_id"]) for item in filtered_profiles[:100]],
            format_func=lambda uid: next(
                (
                    f"{row.get('first_name') or 'Пользователь'} (@{row.get('username') or 'скрыт'})"
                    for row in filtered_profiles
                    if int(row["user_id"]) == uid
                ),
                str(uid),
            ),
        )
        chosen_profile = next(
            (row for row in filtered_profiles if int(row["user_id"]) == int(chosen_user_id)),
            {},
        )
        action_cols = st.columns(2)
        if action_cols[0].button("Перейти в карточку профиля", key="osint-open-profile", width="stretch"):
            open_profile(int(chosen_user_id))
            st.rerun()
        username = str(chosen_profile.get("username") or "").strip()
        maigret_disabled = not username or not is_maigret_available()
        if action_cols[1].button(
            "Обогатить через Maigret",
            key="osint-maigret-enrich",
            width="stretch",
            disabled=maigret_disabled,
            help="Запускает Maigret по username и сохраняет найденные внешние аккаунты в карточку профиля.",
        ):
            run_maigret_enrichment(int(chosen_user_id), username)
            st.rerun()
        if not username:
            st.caption("Maigret недоступен для выбранного профиля: нет username.")
        elif not is_maigret_available():
            st.caption("Maigret не установлен в текущем окружении.")

    table_cols = st.columns(2)
    with table_cols[0]:
        st.markdown("### Telegram-группы")
        st.dataframe(pd.DataFrame(snapshot["group_stats"]), width="stretch", hide_index=True)
    with table_cols[1]:
        st.markdown("### Пересечения групп")
        overlap_rows = snapshot["group_overlaps"]
        if overlap_rows:
            st.dataframe(pd.DataFrame(overlap_rows), width="stretch", hide_index=True)
        else:
            st.info("На текущем датасете пересечения групп не обнаружены.")

def run_search(mode_key: str, query: str, min_osint: int, exposure_filter: str, username_only: bool) -> tuple[list[dict[str, Any]], str]:
    engine = get_search_engine()
    if mode_key == "hybrid":
        raw_results = engine.search_hybrid(query, top_k=100)
    else:
        raw_results = engine.search(query, top_k=100)

    filtered_results = []
    for row in raw_results:
        if int(row.get("osint_score") or 0) < min_osint:
            continue
        if exposure_filter != "all" and row.get("exposure_level") != exposure_filter:
            continue
        if username_only and not row.get("username"):
            continue
        filtered_results.append(row)

    if not filtered_results:
        summary = f"Запрос: {query} | режим: {'Гибридный' if mode_key == 'hybrid' else 'Семантический'} | после фильтров: 0"
    else:
        top = filtered_results[0]
        summary = (
            f"Запрос: {query} | режим: {'Гибридный' if mode_key == 'hybrid' else 'Семантический'} | "
            f"кандидатов: {len(raw_results)} | после фильтров: {len(filtered_results)} | "
            f"лучший профиль: @{top.get('username') or 'скрыт'} | "
            f"NLP={top.get('score', 0):.2f}, гибрид={top.get('hybrid_score', 0):.2f}, "
            f"OSINT={top.get('osint_score', 0)}, совпадения={top.get('matched_terms') or '-'}"
        )
    return filtered_results, summary

def render_search_page() -> None:
    st.markdown("## NLP-поиск")

    query = st.text_input("Поисковый запрос", value=st.session_state.get("search_query", ""))
    cols = st.columns([1.2, 1, 1, 1])
    with cols[0]:
        mode_label = st.radio("Режим поиска", ["Семантический", "Гибридный"], horizontal=True)
    with cols[1]:
        min_osint = st.slider("Мин. OSINT-балл", min_value=0, max_value=100, value=0, step=5)
    with cols[2]:
        exposure_filter = st.selectbox("Уровень следа", ["all", "high", "medium", "low"], format_func=lambda x: "любой" if x == "all" else format_exposure(x))
    with cols[3]:
        username_only = st.checkbox("Только с username", value=False)

    action_cols = st.columns(2)
    if action_cols[0].button("Искать", width="stretch"):
        mode_key = "hybrid" if mode_label == "Гибридный" else "semantic"
        results, summary = run_search(mode_key, query, min_osint, exposure_filter, username_only)
        st.session_state["search_query"] = query
        st.session_state["search_results"] = results
        st.session_state["search_summary"] = summary
        st.session_state["search_compare"] = ""
        st.rerun()

    if action_cols[1].button("Сравнить режимы", width="stretch"):
        engine = get_search_engine()
        comparison = engine.compare_search_modes(query, top_k=15)
        base_results, _ = run_search("semantic", query, min_osint, exposure_filter, username_only)
        hybrid_results, summary = run_search("hybrid", query, min_osint, exposure_filter, username_only)
        st.session_state["search_query"] = query
        st.session_state["search_results"] = hybrid_results
        st.session_state["search_summary"] = summary
        st.session_state["search_compare"] = (
            f"Сравнение режимов | движок={comparison['backend']} | "
            f"базовая выдача={len(base_results)} | гибридная выдача={len(hybrid_results)} | "
            f"общих профилей={comparison['overlap_count']} | новых в гибриде={comparison['changed_count']}"
        )
        st.rerun()

    if st.session_state.get("search_summary"):
        st.info(st.session_state["search_summary"])
    if st.session_state.get("search_compare"):
        st.caption(st.session_state["search_compare"])

    results = st.session_state.get("search_results", [])
    if results:
        export_rows = pd.DataFrame(results[:25])
        st.download_button(
            "Скачать текущую выдачу в CSV",
            data=export_rows.to_csv(sep=";", index=False).encode("utf-8-sig"),
            file_name="streamlit_search_results.csv",
            mime="text/csv",
        )

    for result in results[:15]:
        username = f"@{result['username']}" if result.get("username") else "[скрыт]"
        upper = st.columns([5, 2])
        with upper[0]:
            st.markdown(f"**{result.get('first_name') or 'Пользователь'}**  \n{username}")
            st.markdown(
                exposure_badge(str(result.get("exposure_level") or "")),
                unsafe_allow_html=True,
            )
            st.caption(
                f"NLP={result.get('score', 0):.2f} | hybrid={result.get('hybrid_score', 0):.2f} | "
                f"OSINT={result.get('osint_score', 0)} | groups={result.get('group_count', 0)} | sites={result.get('site_count', 0)}"
            )
        with upper[1]:
            if st.button("Карточка профиля", key=f"search-open-{result['user_id']}"):
                open_profile(int(result["user_id"]))
                st.rerun()
        st.write(result.get("bio") or "Bio отсутствует.")
        if result.get("matched_terms"):
            st.caption(f"Совпавшие термины: {result['matched_terms']}")
        if result.get("site_list"):
            st.caption(f"Площадки: {result['site_list']}")

def render_profile_page() -> None:
    st.markdown("## Карточка профиля")
    show_enrichment_flash()
    profiles = load_profile_index(limit=5000)
    if not profiles:
        st.warning("В базе пока нет профилей.")
        return

    default_user_id = int(st.session_state.get("selected_profile_id") or profiles[0]["user_id"])
    profile_map = {int(row["user_id"]): row for row in profiles[:1000]}
    if default_user_id not in profile_map:
        default_user_id = int(profiles[0]["user_id"])

    selected_user_id = st.selectbox(
        "Выберите профиль",
        [int(row["user_id"]) for row in profiles[:1000]],
        index=[int(row["user_id"]) for row in profiles[:1000]].index(default_user_id),
        format_func=lambda uid: (
            f"{profile_map[uid].get('first_name') or 'Пользователь'} "
            f"(@{profile_map[uid].get('username') or 'скрыт'}) | OSINT {profile_map[uid].get('osint_score', 0)}"
        ),
    )
    st.session_state["selected_profile_id"] = int(selected_user_id)

    data = load_profile_card(int(selected_user_id))
    profile = data["profile"]

    pdf_download("Скачать PDF карточки", profile_pdf, f"profile-{selected_user_id}.pdf", data)

    pdf_download("Скачать обезличенную сводку", anonymous_pdf, "summary.pdf", data)
    with st.expander("История изменений полей и ручных решений"):
        history(int(selected_user_id))
    top_cols = st.columns([1.1, 2.2])
    with top_cols[0]:
        image_path = local_photo_path(str(profile.get("photo_path") or ""))
        if image_path:
            st.image(image_path, width="stretch")
        else:
            st.info("Аватар недоступен")
    with top_cols[1]:
        username = f"@{profile['username']}" if profile.get("username") else "[скрыт]"
        st.markdown(f"### {profile.get('first_name') or 'Пользователь'}")
        st.markdown(f"**Username:** {username}")
        st.markdown(exposure_badge(str(profile.get("exposure_level") or "")), unsafe_allow_html=True)
        st.caption(
            f"OSINT-балл: {profile.get('osint_score', 0)} | групп: {profile.get('group_count', 0)} | "
            f"внешних аккаунтов: {profile.get('account_count', 0)}"
        )
        st.write(profile.get("bio") or "Bio отсутствует.")
        if profile.get("username"):
            action_cols = st.columns(2)
            if action_cols[0].button(
                "Запустить Sherlock",
                key=f"profile-sherlock-{selected_user_id}",
                width="stretch",
            ):
                with st.spinner("Выполняется Sherlock-проверка..."):
                    result = process_username_check(int(selected_user_id), str(profile["username"]))
                    invalidate_views()
                    st.session_state["enrichment_flash"] = result
                    st.rerun()
            maigret_available = is_maigret_available()
            if action_cols[1].button(
                "Обогатить через Maigret",
                key=f"profile-maigret-{selected_user_id}",
                width="stretch",
                disabled=not maigret_available,
                help="Глубокая проверка username через Maigret с сохранением результатов в таблицу внешних аккаунтов.",
            ):
                run_maigret_enrichment(int(selected_user_id), str(profile["username"]))
                st.rerun()
            if not maigret_available:
                st.caption("Maigret не установлен в текущем окружении, поэтому кнопка обогащения отключена.")
        else:
            st.warning("У этого профиля нет username, поэтому внешние проверки не запускаются.")

    if profile.get("username"):
        with st.expander("Добавить ссылку GitHub"):
            with st.form(f"github-{selected_user_id}", clear_on_submit=True):
                url = st.text_input("Ссылка на профиль GitHub", placeholder="https://github.com/username")
                if st.form_submit_button("Добавить кандидата"):
                    try:
                        add_github_candidate(int(selected_user_id), profile["username"], url)
                    except ValueError:
                        st.warning("Укажите ссылку на профиль GitHub без пути к репозиторию и параметров.")
                    except database.StaleUsernameCheck:
                        st.warning("Ник изменился. Обновите карточку.")
                    else:
                        invalidate_views()
                        st.session_state["enrichment_flash"] = {
                            "status": "done", "message": "Ссылка добавлена для проверки. Владелец пока не подтверждён."}
                        st.rerun()
    review_cols = st.columns(2)
    if review_cols[0].button("Проверить через SpiderFoot", key=f"sf-{selected_user_id}",
                             disabled=not profile.get("username") or not is_spiderfoot_available()):
        with st.spinner("SpiderFoot ищет аккаунты-кандидаты..."):
            result = process_spiderfoot_check(int(selected_user_id), str(profile["username"]))
            invalidate_views()
            st.session_state["enrichment_flash"] = result
        st.rerun()
    if review_cols[1].button("Сопоставить профили", key=f"qwen-{selected_user_id}"):
        with st.spinner("Локальная модель анализирует данные профилей..."):
            result = process_qwen_review(int(selected_user_id))
            invalidate_views()
            st.session_state["enrichment_flash"] = result
        st.rerun()
    st.caption("Локальная модель: текстовый разбор без калиброванной вероятности; "
               "автоматическое получение данных пока поддерживается для GitHub.")

    groups_text = ", ".join(item["group_name"] for item in data["groups"]) or "Нет групп"
    st.markdown("### Telegram-присутствие")
    st.write(f"Чаты: {groups_text}")
    st.write(f"Статус Sherlock: {profile.get('sherlock_status') or 'не выполнялась'}")
    st.write(f"Статус Snoop: {profile.get('snoop_status') or 'не выполнялась'}")
    st.write(f"Статус Maigret: {profile.get('maigret_status') or 'не выполнялась'}")
    if profile.get("sherlock_run_note"):
        st.caption(f"Примечание запуска: {profile['sherlock_run_note']}")

    st.markdown("### Разбор OSINT-оценки")
    for line in build_osint_breakdown(profile):
        st.write(f"- {line}")

    st.markdown("### Найденные внешние аккаунты")
    if not data["social_accounts"]:
        st.info("Внешние аккаунты пока не найдены.")
    for account in data["social_accounts"]:
        st.markdown(f"**{account['site_name']}**  \n{account['profile_url']}")
        st.markdown(
            confidence_badge(str(account.get("confidence_level") or ""))
            + review_badge(str(account.get("review_status") or "")),
            unsafe_allow_html=True,
        )
        if account.get("identity_verdict") == "insufficient_evidence":
            st.caption("Требуется ручная проверка. Балл скрыт из-за нехватки данных.")
        else:
            st.caption(f"Балл сходства {account['confidence_score']} из 100")
        for found in account["discoveries"]:
            st.caption(f"{found['source']} · {found['checked_at']} · {found['profile_url']}")
        if account.get("qwen_review"):
            st.text(format_model_review(account["qwen_review"]))
        if account.get("match_reasons"):
            st.write(f"Причины совпадения: {account['match_reasons']}")
        if account.get("review_note"):
            st.caption(f"Комментарий модерации: {account['review_note']}")

        review_cols = st.columns(3)
        if review_cols[0].button("Подтвердить", key=f"review-confirm-{account['id']}"):
            database.update_social_account_review(int(account["id"]), "confirmed", "Подтверждено вручную в Streamlit")
            invalidate_views()
            st.rerun()
        if review_cols[1].button("Отклонить", key=f"review-reject-{account['id']}"):
            database.update_social_account_review(int(account["id"]), "rejected", "Отклонено вручную в Streamlit")
            invalidate_views()
            st.rerun()
        if review_cols[2].button("Сбросить в ожидание", key=f"review-reset-{account['id']}"):
            database.update_social_account_review(int(account["id"]), "pending", "")
            invalidate_views()
            st.rerun()

    st.markdown("### Последняя проверка Sherlock")
    if profile.get("sherlock_status"):
        st.caption(f"{profile['sherlock_status']} · {profile['sherlock_checked_at']} · "
                   f"найдено {profile['sherlock_found_count']}")
        if profile.get("sherlock_error_text"):
            st.text(profile["sherlock_error_text"])
    else:
        st.info("Sherlock ещё не проверял этот профиль.")

def export_bytes(kind, user_id=None):
    """Use a private temporary location for path-based legacy exporters."""
    writers = {"Базовый CSV": database.export_baseline_csv,
               "Расширенный CSV": database.export_enriched_csv,
               "Анализ OSINT": database.export_osint_report_csv,
               "Сводка по курсовой": database.export_coursework_report_markdown}
    with TemporaryDirectory(prefix="osint-report-") as directory:
        target = Path(directory) / "report"
        if kind == "Карточка профиля" and user_id is not None:
            database.export_profile_report_markdown(int(user_id), path=target)
        else:
            writers[kind](path=target)
        return target.read_bytes()


def render_exports_page() -> None:
    st.header("Экспорт и отчёты")
    user_id = st.session_state.get("selected_profile_id")
    formats = {"Базовый CSV": "nlp_dataset.csv", "Расширенный CSV": "nlp_dataset_enriched.csv",
               "Анализ OSINT": "osint_report.csv", "Сводка по курсовой": "summary_report.md"}
    if user_id is not None:
        formats = {"Обезличенная сводка": "summary.pdf", **formats,
                   "Карточка профиля": f"profile-{int(user_id)}.md",
                   "Полная карточка": f"profile-{int(user_id)}.pdf"}
    choice = st.selectbox("Содержимое файла", list(formats))
    if choice == "Обезличенная сводка":
        st.caption("В PDF попадут только счётчики выбранной карточки. Имя, ссылки и тексты исключены.")
    else:
        st.caption("Файл может содержать персональные данные. Для показа используйте обезличенную сводку.")
    if user_id is None:
        st.info("Чтобы скачать персональный отчёт, выберите профиль в разделе «Карточка профиля».")
    if not st.button("Подготовить файл", type="primary"):
        return
    name = formats[choice]
    try:
        if name.endswith(".pdf"):
            card = database.get_profile_card(int(user_id))
            writer = anonymous_pdf if choice == "Обезличенная сводка" else profile_pdf
            pdf_download("Скачать " + name, writer, name, card)
        else:
            payload = export_bytes(choice, user_id)
            st.download_button("Скачать " + name, data=payload, file_name=name,
                               mime="text/csv" if name.endswith(".csv") else "text/markdown",
                               on_click="ignore")
    except (OSError, ValueError, KeyError, sqlite3.Error):
        st.error("Файл не подготовлен. Проверьте доступ к базе и наличие выбранной карточки.")


def main() -> None:
    configure_page()
    demo = "--demo" in sys.argv[1:]
    if not demo and "--login" in sys.argv[1:]:
        from web_login import allow_access
        if not allow_access():
            return
    render_brand(demo)
    if demo:
        with st.sidebar:
            selected = st.radio("Раздел", ["Контрольные пары", "Проверка прямой ссылки",
                                           "Эксперименты", "Проверка на 16 сценариях",
                                           "Лаборатория моделей",
                                           "Граф связей", "Диагностика"], key="demo_nav", label_visibility="collapsed")
            st.html('<div class="mode-note"><b>Автономный режим</b>Только вымышленные профили. '
                    'Telegram и рабочая база отключены.</div>')
        if selected == "Лаборатория моделей":
            render_lab()
        elif selected == "Проверка прямой ссылки":
            render_link_check()
        elif selected == "Проверка на 16 сценариях":
            render_holdout()
        elif selected == "Граф связей":
            st.header("Граф связей")
            st.caption("Учебный пример из трёх профилей. Наведите курсор на середину линии, чтобы увидеть источник связи.")
            render_graph(demo_graph(), key="demo_graph")
        elif selected == "Диагностика":
            render_system(demo=True)
        elif selected == "Эксперименты":
            render_experiments()
        else:
            render_demo()
        return

    try:
        database.init_db()
    except RuntimeError:
        st.error("SQLite недоступна. Рабочий режим остановлен. Для демонстрации доступен --demo.")
        render_system()
        return
    selected_page = render_sidebar()

    if selected_page == "Главная":
        render_main_page()
    elif selected_page == "Сбор данных":
        render_collection_page()
    elif selected_page == "OSINT-анализ":
        render_osint_page()
    elif selected_page == "NLP-поиск":
        render_search_page()
    elif selected_page == "Карточка профиля":
        render_profile_page()
    elif selected_page == "Граф связей":
        st.header("Граф сохранённых связей")
        data = get_link_analysis()
        render_graph(data["graph"], key="profile_graph")
    elif selected_page == "Эксперименты":
        render_experiments()
    elif selected_page == "Лаборатория моделей":
        render_lab()
    elif selected_page == "Диагностика":
        render_system()
    elif selected_page == "Экспорт и отчеты":
        render_exports_page()


if __name__ == "__main__":
    main()
