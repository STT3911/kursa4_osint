"""Read-only views for saved benchmarks and a controlled demonstration."""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from html import escape
import networkx as nx
import plotly.graph_objects as go
import streamlit as st

from link_graph import build_link_graph
from pdf_report import METHOD_NAMES, OUTCOME_NAMES, experiment_pdf, percent, profile_pdf


ROOT = Path(__file__).resolve().parent
EXPERIMENTS = {
    "Расширенная выборка": ("identity_extended_results.json", "identity_extended_synthetic.csv"),
    "Исходный контрольный тест": ("identity_synthetic_results.json", "identity_synthetic.csv"),
}
SCENARIO_NAMES = {
    "direct_link": "Прямая ссылка", "nickname_collision": "Совпавший ник",
    "translated_description": "Описание на другом языке", "shared_name": "Совпавшее имя",
    "renamed_account": "Другой ник", "contradictory_projects": "Разные проекты",
    "sparse_confirmed": "Только ссылка", "generic_description": "Общие интересы",
    "missing_fields": "Нет описаний", "similar_nickname": "Похожие ники",
}
METRICS = {"precision": "Precision", "recall": "Recall", "f1": "F1",
           "coverage_known": "Покрытие"}
COLORS = {"rules": "#8ba1b7", "trained": "#5e9ff5", "qwen": "#34c8a6"}


def read_experiment(name: str) -> tuple[dict, list[dict]]:
    report_name, fixture_name = EXPERIMENTS[name]
    report = json.loads((ROOT / "docs" / report_name).read_text(encoding="utf-8"))
    fixture = ROOT / "tests" / "fixtures" / fixture_name
    if hashlib.sha256(fixture.read_bytes()).hexdigest() != report["data_sha256"]:
        raise ValueError("Контрольная сумма выборки отличается от отчёта.")
    if not report.get("synthetic_only") or report.get("report_version") != 2:
        raise ValueError("Требуется сохранённый синтетический отчёт версии 2.")
    with fixture.open("r", encoding="utf-8-sig", newline="") as source:
        rows = [r for r in csv.DictReader(source, delimiter=";") if r["split"] == "test"]
    if [case["pair"] for case in report["cases"]] != list(range(1, len(rows) + 1)):
        raise ValueError("Число или порядок тестовых пар в отчёте не совпадает с выборкой.")
    return report, rows


def pdf_download(label, generate, filename, data, **kwargs):
    try:
        payload = generate(data, **kwargs)
    except (ImportError, OSError) as exc:
        st.warning(f"PDF недоступен ({type(exc).__name__}). Проверьте зависимости ReportLab и matplotlib.")
        return
    st.download_button(label, data=payload, file_name=filename,
                       mime="application/pdf", width="stretch")


def style_chart(fig, height=350):
    fig.update_layout(template="plotly_dark", height=height, paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="#101b28", font={"family": "Inter, Arial, sans-serif",
                                                   "color": "#dae6ef"},
                      margin={"l": 18, "r": 18, "t": 25, "b": 25},
                      legend={"orientation": "h", "y": 1.08})
    return fig


def method_label(report, key):
    return report["classifier"] if key == "trained" else METHOD_NAMES.get(key, key)


def select_experiment(key):
    name = st.selectbox("Эксперимент", list(EXPERIMENTS), key=key)
    try:
        return read_experiment(name)
    except (OSError, ValueError, KeyError) as exc:
        st.error(f"Сохранённый эксперимент недоступен ({type(exc).__name__}).")
        return None


def render_experiments():
    st.header("Экспериментальная оценка")
    selected = select_experiment("experiment_choice")
    if selected is None:
        return
    report, _ = selected
    methods = report["methods"]
    reference = next(iter(methods.values()))
    cols = st.columns(4)
    cols[0].metric("Пар в выборке", report["rows_total"])
    cols[1].metric("Тестовых пар", reference["test_pairs"])
    cols[2].metric("Размеченных в тесте", reference["known_labels"])
    cols[3].metric("Без эталонной метки", reference["unknown_labels"])
    st.info("Синтетические примеры. Точность на реальных профилях этим опытом не измеряется.")
    fig = go.Figure()
    for key, values in methods.items():
        fig.add_bar(name=method_label(report, key), x=list(METRICS.values()),
                    y=[values.get(metric) for metric in METRICS],
                    marker_color=COLORS.get(key, "#8ba1b7"),
                    text=[percent(values.get(metric)) for metric in METRICS], textposition="auto")
    fig.update_layout(barmode="group", yaxis={"range": [0, 1.12], "tickformat": ".0%"})
    st.subheader("Метрики качества и покрытие")
    st.plotly_chart(style_chart(fig), width="stretch")

    st.subheader("Решения на размеченных парах")
    columns = {"tp": "Верные совпадения", "fp": "Ложные совпадения", "tn": "Верные различия",
               "fn": "Пропущенные совпадения", "refusals_known": "Воздержания", "errors_known": "Ошибки"}
    result_table = [{"Метод": method_label(report, k),
                     **{label: m[field] for field, label in columns.items()}}
                    for k, m in methods.items()]
    st.dataframe(result_table, hide_index=True, width="stretch")
    st.caption("TP, FP, TN и FN учитывают явные решения. Отказы и ошибки имеют отдельные счётчики.")
    names = {1: "Один человек", 0: "Разные люди", None: "Неизвестно"}
    cases = [{"Пара": case["pair"], "Эталон": names[case["label"]],
              **{method_label(report, k): OUTCOME_NAMES.get(case.get(k), "—") for k in methods}}
             for case in report["cases"]]
    with st.expander("Результат по каждой тестовой паре"):
        st.dataframe(cases, hide_index=True, width="stretch")
    qwen = methods.get("qwen")
    if qwen:
        st.subheader("Задержка локальной модели")
        elapsed = [qwen["first_pair_seconds"], *qwen["subsequent_pair_seconds"]]
        peaks = [entry["peak_cuda_allocated_bytes"] for entry in qwen.get("runtime_by_pair", [])
                 if entry and entry.get("peak_cuda_allocated_bytes")]
        if peaks:
            st.caption(f"Пик памяти PyTorch на GPU — {max(peaks) / 2**30:.2f} ГиБ. "
                       f"Общее время обработки пар — {sum(elapsed):.1f} с. "
                       "Нулевое время возможно при раннем отказе до генерации.")
        timing = go.Figure(go.Bar(x=list(range(1, len(elapsed) + 1)), y=elapsed,
                                  marker_color=["#5e9ff5"] + ["#34c8a6"] * (len(elapsed) - 1)))
        timing.update_layout(xaxis_title="Номер пары", yaxis_title="Секунды")
        st.plotly_chart(style_chart(timing, height=280), width="stretch")
    st.caption(f"SHA-256 набора: {report['data_sha256']}")
    pdf_download("Скачать PDF эксперимента", experiment_pdf, "experiment.pdf", report)


EDGE_NAMES = {"group": "Общая группа", "interact": "Наблюдаемое взаимодействие",
              "group+interact": "Группа и взаимодействие"}
EDGE_COLORS = {"group": "#7c8fa8", "interact": "#5e9ff5", "group+interact": "#34c8a6"}


def render_graph(graph, *, key):
    if graph is None or graph.number_of_nodes() == 0:
        st.info("Нет сохранённых связей.")
        return
    ids = sorted(graph.nodes, key=lambda node: (-graph.degree[node], node))[:50]
    shown = graph.subgraph(ids)
    selected = st.multiselect("Типы связей", list(EDGE_NAMES), default=list(EDGE_NAMES),
                              format_func=EDGE_NAMES.get, key=f"{key}_edges")
    pos = nx.spring_layout(shown, seed=42)
    blocks = {kind: [] for kind in EDGE_NAMES}
    for u, v, attrs in shown.edges(data=True):
        kind = attrs.get("edge_type")
        if kind in selected:
            blocks[kind].append((u, v, attrs))
    fig = go.Figure()
    hover_x, hover_y, hover_text = [], [], []
    for kind, edges in blocks.items():
        x, y = [], []
        for u, v, attrs in edges:
            x.extend([float(pos[u][0]), float(pos[v][0]), None])
            y.extend([float(pos[u][1]), float(pos[v][1]), None])
            hover_x.append(float((pos[u][0] + pos[v][0]) / 2))
            hover_y.append(float((pos[u][1] + pos[v][1]) / 2))
            details = [EDGE_NAMES[kind]]
            details.extend(escape(str(g)) for g in attrs.get("groups", []))
            for item in attrs.get("interactions", []):
                event = {"reply": "Ответ", "forward": "Пересылка", "mention": "Упоминание"}.get(
                    item.get("kind", ""), "Взаимодействие")
                details.append(escape(" · ".join(str(part) for part in
                    (event, item.get("group_name"), item.get("recorded_at")) if part)))
            hover_text.append("<br>".join(details))
        if edges:
            fig.add_scatter(x=x, y=y, mode="lines", name=EDGE_NAMES[kind],
                            line={"color": EDGE_COLORS[kind], "width": 2.5}, hoverinfo="skip")
    fig.add_scatter(x=hover_x, y=hover_y, mode="markers",
                    marker={"size": 13, "color": "rgba(52,200,166,0.15)"},
                    text=hover_text, hovertemplate="%{text}<extra></extra>", showlegend=False)
    labels = [escape(str(shown.nodes[node].get("label", node))) for node in ids]
    fig.add_scatter(x=[float(pos[node][0]) for node in ids],
                    y=[float(pos[node][1]) for node in ids], mode="markers+text",
                    text=labels, textposition="top center", name="Профили",
                    marker={"size": 20, "color": "#5e9ff5", "line": {"width": 2, "color": "#dae6ef"}},
                    hovertemplate="%{text}<extra></extra>")
    fig.update_layout(xaxis={"visible": False}, yaxis={"visible": False},
                      hovermode="closest", dragmode="pan")
    st.plotly_chart(style_chart(fig, 460), width="stretch")
    st.caption(f"Показано {len(ids)} из {graph.number_of_nodes()} профилей. "
               "Связь указывает на группу или наблюдаемое взаимодействие.")


def demo_graph():
    profiles = [{"user_id": 1, "username": "demo_cedar"},
                {"user_id": 2, "username": "demo_nimbus"},
                {"user_id": 3, "username": "demo_quartz"}]
    return build_link_graph(profiles,
                            [{"user_id": 1, "group_name": "Учебная группа"},
                             {"user_id": 2, "group_name": "Учебная группа"}], [],
                            [{"from_user_id": 2, "to_user_id": 3, "interaction_type": "reply",
                              "group_name": "Учебный чат", "recorded_at": "synthetic"}])


def render_demo():
    st.header("Демонстрация сопоставления")
    st.info("Изолированные вымышленные данные. Сетевые сборщики, Telegram и рабочая база здесь не используются.")
    selected = select_experiment("demo_experiment")
    if selected is None:
        return
    report, rows = selected
    cases = report["cases"]
    labels = {1: "Один человек", 0: "Разные люди", None: "Принадлежность не установлена"}
    i = st.selectbox("Контрольная пара", list(range(len(rows))),
                     format_func=lambda i: f"№ {i + 1} · {SCENARIO_NAMES.get(rows[i].get('scenario'), labels[cases[i]['label']])}")
    row, case = rows[i], cases[i]
    st.caption(f"Эталон: {labels[case['label']]}")
    left, right = st.columns(2)
    for col, title, fields in (
        (left, "Telegram", [("Имя", "telegram_name"), ("Ник", "telegram_username"),
                            ("Описание", "telegram_bio"), ("Ссылка", "telegram_links")]),
        (right, "Внешний профиль", [("Имя", "account_name"), ("Ник", "observed_username"),
                                   ("Описание", "account_bio"), ("Адрес", "observed_profile_url")]),
    ):
        with col:
            st.subheader(title)
            for label, field in fields:
                st.caption(label)
                st.text(row.get(field) or "—")
    outcomes = []
    for col, key in zip(st.columns(len(report["methods"])), report["methods"]):
        value = OUTCOME_NAMES.get(case.get(key), "Нет результата")
        with col.container(border=True):
            st.caption(method_label(report, key))
            st.markdown(f"**{value}**")
        outcomes.append(f"{method_label(report, key)}: {value}")
    st.caption("Показаны фактические решения сохранённого прогона. Эталон задан генератором тестовых пар.")
    data = {"profile": {"first_name": row["telegram_name"], "username": row["telegram_username"],
                        "bio": row["telegram_bio"]},
            "social_accounts": [{"site_name": row["site_name"], "profile_url": row["profile_url"],
                                 "review_status": "pending", "demo_outcomes": "\n".join(outcomes)}],
            "groups": []}
    pdf_download("Скачать PDF контрольной пары", profile_pdf, "demo-profile.pdf", data, synthetic=True)
    st.subheader("Пример графа связей")
    render_graph(demo_graph(), key="demo_graph")
