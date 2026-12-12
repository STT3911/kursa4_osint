"""Read-only views for saved benchmarks and a controlled demonstration."""
from __future__ import annotations

import csv
import hashlib
import json
from math import isfinite
from pathlib import Path
from html import escape
import networkx as nx
import plotly.graph_objects as go
import streamlit as st

from link_graph import build_link_graph
from pdf_report import (METHOD_NAMES, OUTCOME_NAMES, HOLDOUT_NAMES, experiment_pdf,
                        percent, pair_pdf, holdout_pdf, interval_text)
from scripts.train_identity_matcher import QWEN_OUTCOMES, decision_metrics
from scripts.holdout import bundled_report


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
    if report.get("synthetic_only") is not True or report.get("report_version") != 2:
        raise ValueError("Требуется сохранённый синтетический отчёт версии 2.")
    with fixture.open("r", encoding="utf-8-sig", newline="") as source:
        records = list(csv.DictReader(source, delimiter=";"))
    if report["rows_total"] != len(records) or any(row["origin"] != "synthetic" for row in records):
        raise ValueError("Состав набора данных изменился.")
    if not isinstance(report["classifier"], str) or not report["classifier"].strip():
        raise ValueError("Отсутствует название классификатора.")
    rows = [r for r in records if r["split"] == "test"]
    if [case["pair"] for case in report["cases"]] != list(range(1, len(rows) + 1)):
        raise ValueError("Число или порядок тестовых пар в отчёте не совпадает с выборкой.")
    validate_cases(report, rows)
    return report, rows


def validate_cases(report, rows):
    labels = [{"1": 1, "0": 0, "unknown": None}[row["label"]] for row in rows]
    if not labels or any(row["origin"] != "synthetic" for row in rows):
        raise ValueError("Ожидались синтетические данные.")
    if labels != [entry["label"] for entry in report["cases"]]:
        raise ValueError("Эталонные метки не совпадают.")
    methods = report["methods"]
    if set(methods) not in ({"rules", "trained"}, {"rules", "trained", "qwen"}):
        raise ValueError("Неизвестный состав методов.")
    for key, metrics in methods.items():
        outcomes = [entry[key] for entry in report["cases"]]
        if not set(outcomes) <= set(OUTCOME_NAMES):
            raise ValueError("Неизвестное решение.")
        if any(metrics[k] != value for k, value in decision_metrics(labels, outcomes).items()):
            raise ValueError("Сводка и результаты отдельных пар расходятся.")
    if "qwen" in methods:
        qwen = methods["qwen"]
        if (len(qwen["subsequent_pair_seconds"]) + 1 != len(rows)
                or len(qwen["runtime_by_pair"]) != len(rows)):
            raise ValueError("Неполные измерения Qwen.")
        times = [qwen["first_pair_seconds"], *qwen["subsequent_pair_seconds"]]
        peaks = [entry.get("peak_cuda_allocated_bytes", 0) for entry in qwen["runtime_by_pair"] if entry]
        if any(type(n) not in (int, float) or not isfinite(n) or n < 0
               for n in times + [value for value in peaks if value is not None]):
            raise ValueError("Некорректное время или объём памяти.")
        for case in report["cases"]:
            if case["qwen"] != "error" and QWEN_OUTCOMES[case["qwen_verdict"]] != case["qwen"]:
                raise ValueError("Ответ Qwen расходится с решением.")


def pdf_download(label, generate, filename, data, **kwargs):
    try:
        payload = generate(data, **kwargs)
    except (ImportError, OSError) as exc:
        st.warning(f"PDF недоступен ({type(exc).__name__}). Проверьте зависимости ReportLab и matplotlib.")
        return
    st.download_button(label, data=payload, file_name=filename,
                       mime="application/pdf", width="stretch", on_click="ignore")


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
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        st.error(f"Проверка отчёта не пройдена ({type(exc).__name__}). Восстановите JSON и CSV из одной версии проекта.")
        return None


def render_link_check():
    from qwen_identity import PROMPT_VERSION, record, validate_response
    from scripts.check_profile_links import pair, response

    st.header("Проверка прямой ссылки")
    st.caption(f"Версия {PROMPT_VERSION}. Учебный пример с заданным ответом. "
               "Сеть, рабочая база и генерация Qwen отключены.")
    left, right = pair()
    route = st.radio("Условия проверки", ["Прямая ссылка", "Ссылка отсутствует",
                                        "Чужой адрес", "Ник не подтверждён", "Ошибка цитирования"],
                     key="link_scenario", horizontal=True)
    candidate = response()
    if route == "Ссылка отсутствует":
        left["links"] = ""
    elif route == "Чужой адрес":
        left["links"] = "https://profiles.example/@other-team"
    elif route == "Ник не подтверждён":
        right["observed_username"] = ""
    elif route == "Ошибка цитирования":
        candidate["matches"][0]["right_quote"] = "Another project"
    a, b = record(left, telegram=True), record(right)
    data = {"platform": "Example", "fields": [
        ["Имя", a["name"], b["name"]], ["Ник", a["username"], b["username"] or "—"],
        ["Описание", a["bio"], b["bio"]], ["Ссылка", a["links"] or "—", right["observed_profile_url"]]]}
    st.html(comparison_html(data))
    st.caption("Во всех сценариях на вход подаётся одинаковый вердикт «Вероятное совпадение». "
               "Меняются исходные поля или дословность цитаты.")
    try:
        result = validate_response(json.dumps(candidate), a, b, observed_url=right["observed_profile_url"])
    except ValueError:
        st.error("Ответ отклонён. В правой карточке нет цитаты «Another project». "
                 "Этот сбой не считается различием профилей.")
    else:
        if result["verdict"] == "likely_same_person":
            st.success("Вердикт сохранён. Адрес ссылки совпадает с адресом карточки и наблюдаемым ником.")
        else:
            st.warning("Недостаточно данных. Одного сходства описаний для уверенного вывода мало.")
    st.caption("Совпадение ссылки само по себе не доказывает владение аккаунтом.")


def render_holdout():
    st.header("Проверка на 16 сценариях")
    st.caption("Тест на вымышленных профилях. Прогнозы получены до сверки с файлом эталонов. "
               "Сценарии отличаются от обучающих и уже использовались в лаборатории.")
    version = st.radio("Версия проверки Qwen", [5, 4], horizontal=True, key="holdout_version")
    try:
        report = bundled_report(version)
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        st.error("Проверка данных не пройдена. Восстановите примеры и прогнозы из одной версии проекта.")
        return
    if version == 4:
        st.info("Для совпадения требовалась прямая ссылка на GitHub. Все карточки относятся к Example.")
    else:
        st.info("В версии 5 учитываются прямые ссылки и на другие площадки. "
                "Во всех 16 примерах поле ссылок пустое. Сильное совпадение исключено.")
    cols = st.columns(3)
    cols[0].metric("Пар с эталоном", report["known"])
    cols[1].metric("Без эталона", report["pairs"] - report["known"])
    cols[2].metric("Неполные данные", report["insufficient_inputs"])
    st.subheader("Сравнение методов")
    options = {"Покрытие": "coverage", "Точность совпадений": "precision",
               "Полнота": "recall", "Доля ложных совпадений": "false_matches"}
    choice = st.radio("Показатель", list(options), horizontal=True, key="holdout_metric",
                      label_visibility="collapsed")
    rows = []
    for key, m in report["methods"].items():
        value = m["estimates"][options[choice]]
        rows.append({"Метод": HOLDOUT_NAMES[key],
                     "Доля": f'{value["count"]} из {value["total"]}' if value else "—",
                     choice: percent(value["rate"]) if value else "—",
                     "Интервал Уилсона, 95%": interval_text(value)})
    st.dataframe(rows, hide_index=True, width="stretch")
    st.caption({"coverage": "Доля размеченных пар, по которым метод дал определённый ответ.",
                "precision": "Доля верных среди предсказанных совпадений на размеченных парах. "
                             "Прочерк означает, что метод не предсказал ни одного совпадения.",
                "recall": "Доля найденных совпадений среди всех положительных пар, включая отказы.",
                "false_matches": "Доля ошибочных совпадений среди всех отрицательных пар, включая отказы."
                }[options[choice]])
    st.subheader("Ошибки и отказы")
    st.dataframe([{"Метод": HOLDOUT_NAMES[k], "F1": percent(m["f1"]),
                   "Ложные совпадения": m["fp"], "Пропуски": m["fn"],
                   "Отказы": m["refusals_known"], "Сбои": m["errors_known"],
                   "Отказы без метки": f'{m["refusals_unknown"]} / {m["unknown_labels"]}',
                   "Сбои без метки": m["errors_unknown"]}
                  for k, m in report["methods"].items()], hide_index=True, width="stretch")
    st.caption("Первые пять показателей относятся к размеченным парам. Последние два столбца показывают "
               "отказы и сбои на примерах без эталона. Интервалы предполагают независимые испытания. "
               "Точность на реальных людях по этим данным оценить нельзя.")
    pdf_download("Скачать отчёт по 16 сценариям", holdout_pdf, f"holdout-v{version}.pdf", report)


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
    if "qwen" in methods:
        m = methods["qwen"]
        decisions = m["tp"] + m["fp"] + m["tn"] + m["fn"]
        st.html(f'<div class="study-note"><strong>Qwen дала {decisions} из {m["known_labels"]} '
                f'определённых ответов</strong> на размеченных парах. '
                f'Воздержаний — {m["refusals_known"]}, технических ошибок — {m["errors_known"]}. '
                'Все примеры вымышлены.</div>')
    fig = go.Figure()
    for key, values in methods.items():
        fig.add_bar(name=method_label(report, key), x=list(METRICS.values()),
                    y=[values.get(metric) for metric in METRICS],
                    marker_color=COLORS.get(key, "#8ba1b7"),
                    text=[percent(values.get(metric)) for metric in METRICS], textposition="auto")
    fig.update_layout(barmode="group", yaxis={"range": [0, 1.12], "tickformat": ".0%"})
    st.subheader("Метрики качества и покрытие")
    style_chart(fig, height=355)
    fig.update_layout(legend=dict(x=0, y=1.03, yanchor="bottom"), margin=dict(t=70))
    st.plotly_chart(fig, width="stretch")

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


TRUTH = {1: "Один человек", 0: "Разные люди", None: "Не установлено"}
PAIR_FILTERS = ("Все пары", "Ошибки методов", "Разногласия", "Без эталона")
SYMBOLS = {"ok": "✓", "wrong": "×", "neutral": "–", "uncertain": "!"}


def assessment(label, outcome):
    if outcome == "error":
        return "uncertain", "Сбой метода"
    if outcome == "abstained":
        return "neutral", "Воздержание"
    if label is None:
        return "neutral", "Нет эталона"
    if (outcome == "match") == bool(label):
        return "ok", "Верно"
    return "wrong", "Ложное совпадение" if outcome == "match" else "Пропуск совпадения"


def case_indices(report, category):
    found = []
    for i, case in enumerate(report["cases"]):
        results = {case[k] for k in report["methods"]}
        if (category == "Все пары" or
                category == "Ошибки методов" and any(assessment(case["label"], v)[0] == "wrong" for v in results) or
                category == "Разногласия" and {"match", "different"} <= results or
                category == "Без эталона" and case["label"] is None):
            found.append(i)
    return found


def pair_data(report, row, i, dataset):
    case = report["cases"][i]
    fields = [("Имя", "telegram_name", "account_name"), ("Ник", "telegram_username", "observed_username"),
              ("Описание", "telegram_bio", "account_bio"), ("Ссылка", "telegram_links", "observed_profile_url")]
    outcomes = [(method_label(report, k), OUTCOME_NAMES[case[k]], assessment(case["label"], case[k])[1])
                for k in report["methods"]]
    results = {case[k] for k in report["methods"]}
    if case["label"] is None:
        note = "Для этой пары нет эталона. Определённый ответ нельзя считать верным или ошибочным."
    elif {"match", "different"} <= results:
        note = "Методы дали противоположные ответы. Сравните имена и описания в исходных карточках."
    elif any(assessment(case["label"], v)[0] == "wrong" for v in results):
        note = "Даже совпадающие имена, ник и общий текст могут принадлежать разным людям." if not case["label"] else (
            "Один и тот же человек может менять ник или описывать проект на разных языках.")
    elif results == {"abstained"}:
        note = "Все методы воздержались. Для решения нужны дополнительные сведения."
    elif "abstained" in results:
        note = "Воздержание учитывается отдельно и снижает долю пар с определённым ответом."
    else:
        note = "Эталон задан условиями синтетического теста. Результаты получены в сохранённом прогоне."
    return dict(number=i + 1, dataset=dataset, sha=report["data_sha256"], truth=TRUTH[case["label"]],
                scenario=SCENARIO_NAMES.get(row.get("scenario"), "Контрольный пример"),
                platform=row["site_name"] or "Внешний профиль", outcomes=outcomes, note=note,
                fields=[[title, row[left] or "—", row[right] or "—"] for title, left, right in fields])


def comparison_html(data):
    def cell(value, link):
        style = "empty" if value == "—" else "link-value" if link else ""
        return f'<td class="{style}">{escape(value)}</td>'
    body = "".join(f'<tr><th scope="row">{key}</th>{cell(a, key == "Ссылка")}{cell(b, key == "Ссылка")}</tr>'
                   for key, a, b in data["fields"])
    return ('<div class="comparison"><table aria-label="Сравнение полей профилей"><thead><tr>'
            '<th scope="col">Поле</th><th scope="col">Telegram</th>'
            '<th scope="col">' + escape(data["platform"]) +
            '</th></tr></thead><tbody>' + body + '</tbody></table></div>')


def render_demo():
    with st.container(horizontal=True, vertical_alignment="center"):
        st.header("Демонстрация сопоставления", width="stretch")
        blind = st.toggle("Сначала дать свой ответ", key="demo_blind", width="content")
    a, b = st.columns([1, 1.4], vertical_alignment="center")
    with a:
        selected = select_experiment("demo_experiment")
    if selected is None:
        return
    report, rows = selected
    dataset = st.session_state.demo_experiment
    with b:
        if blind:
            category = PAIR_FILTERS[0]
            st.caption("Сценарии и фильтры скрыты. "
                       "Для каждой пары выберите один из трёх вариантов.")
        else:
            category = st.radio("Показать", PAIR_FILTERS, horizontal=True, key="demo_filter")
    indices = case_indices(report, category)
    if not indices:
        st.info("Таких примеров нет. Переключитесь на «Все пары».")
        return
    slot = f"pair_{report['data_sha256'][:10]}_{category}"

    def option(i):
        title = SCENARIO_NAMES.get(rows[i].get("scenario"), "Контрольный пример")
        return f"Пара № {i+1}" if blind else f"№ {i + 1} · {title}"

    def step(direction):
        j = indices.index(st.session_state[slot])
        st.session_state[slot] = indices[(j + direction) % len(indices)]

    with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
        i = st.selectbox("Контрольная пара", indices, format_func=option, key=slot)
        st.button("Назад", icon=":material/arrow_back:", on_click=step, args=(-1,),
                  disabled=len(indices) < 2, key="demo_prev")
        st.button("Далее", icon=":material/arrow_forward:", on_click=step, args=(1,),
                  disabled=len(indices) < 2, key="demo_next")
    case = report["cases"][i]
    data = pair_data(report, rows[i], i, dataset)
    st.html(comparison_html(data))
    if blind:
        choice = st.radio("Ваш ответ", ["Совпадение", "Разные люди", "Недостаточно данных"],
                          index=None, horizontal=True, key=f"guess_{slot}_{i}")
        if choice is None:
            st.caption("Выберите ответ, чтобы открыть эталон и результаты методов. Ответ не записывается в базу.")
            return
        answer = {"Совпадение": "match", "Разные люди": "different", "Недостаточно данных": "abstained"}[choice]
        st.caption("Ваш ответ · " + assessment(case["label"], answer)[1])
    summary = ('<div class="match-summary"><h3>Решения методов</h3>'
               f'<span>Эталон · <strong>{data["truth"]}</strong></span></div>')
    for key, (name, value, status) in zip(report["methods"], data["outcomes"], strict=True):
        color = assessment(case["label"], case[key])[0]
        summary += (f'<div class="verdict"><strong>{escape(name)}</strong><span>{value}</span>'
                    f'<span class="{color}"><span aria-hidden="true">{SYMBOLS[color]}</span> {status}</span></div>')
    st.html(summary)
    st.caption(data["note"])
    pdf_download("Скачать сравнение в PDF", pair_pdf, f"pair-{i+1}.pdf", data)
