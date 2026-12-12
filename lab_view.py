"""Interactive sandbox restricted to the two bundled synthetic test sets."""
from __future__ import annotations

from hashlib import sha256

import plotly.graph_objects as go
import streamlit as st

from model_lab import BASE, HOLDOUT, FEATURE_NAMES, METHODS, evaluate, fit
from pdf_report import OUTCOME_NAMES, experiment_pdf, percent
from presentation import pdf_download, style_chart

NAMES = dict(zip(FEATURE_NAMES, (
    "Сходство ников", "Точный ник", "Вложение ников", "Длина ника", "Сходство имён",
    "Общие слова", "Вес площадки", "Вес источника", "Глубина URL", "Риск совпадения ника",
    "Риск совпадения на площадке", "Ссылка на поиск"), strict=True))


DEFAULT_BOUNDS = (35, 65)


def reset_controls():
    for key in ("lab_bounds", "lab_features", "lab_guard"):
        st.session_state.pop(key, None)


@st.cache_data(show_spinner=False, max_entries=12)
def fitted_models(challenge, features, dataset_hashes):
    # The digest is part of the cache key even when only a CSV changed on disk.
    return fit(challenge, features)


def lab_results(challenge, features, bounds, guard):
    paths = (BASE, HOLDOUT) if challenge else (BASE,)
    hashes = tuple(sha256(path.read_bytes()).hexdigest() for path in paths)
    fitted = fitted_models(challenge, features, hashes)
    low, high = (v / 100 for v in bounds)
    report, curves = evaluate(challenge, features, low, high, guard, fitted)
    if bounds != DEFAULT_BOUNDS or not guard or features != tuple(FEATURE_NAMES):
        initial = fitted_models(challenge, tuple(FEATURE_NAMES), hashes)
        original, _ = evaluate(challenge=challenge, fitted=initial)
        report["changes"] = differences(report, original)
    return fitted, report, curves


def differences(report, initial):
    result = []
    for key, current in report["methods"].items():
        original = initial["methods"][key]
        result.append({"Алгоритм": key,
                       "Δ F1, п. п.": round(100 * (current["f1"] - original["f1"]), 2),
                       "Δ покрытия, п. п.": round(100 * (current["coverage_known"] - original["coverage_known"]), 2),
                       "Δ ложных совпадений": current["fp"] - original["fp"]})
    return result


def render_lab():
    st.header("Лаборатория моделей")
    st.caption("Только вымышленные профили. Обучение на 64 размеченных парах. "
               "Изменения здесь не затрагивают рабочую модель.")
    left, right = st.columns(2)
    challenge = left.selectbox("Тестовая выборка", [True, False], key="lab_test",
                               format_func=lambda value: "Новые сценарии · 16" if value else "Базовый тест · 20")
    bounds = right.slider("Границы зоны отказа", 0, 100, DEFAULT_BOUNDS, 1, key="lab_bounds")
    with st.container(horizontal=True, vertical_alignment="center"):
        guard = st.checkbox("Проверять достаточность данных до решения", value=True, key="lab_guard")
        st.button("Сбросить настройки", key="lab_reset", on_click=reset_controls)
    with st.expander("Признаки и правила решения"):
        features = tuple(st.multiselect("Включённые признаки", FEATURE_NAMES, default=FEATURE_NAMES,
                                        format_func=NAMES.get, key="lab_features"))
        st.caption("Изменение признаков переобучает четыре модели. Балл ниже нижней границы "
                   "означает разные профили, от верхней включительно — совпадение. Между ними "
                   "система воздерживается. Баллы не калиброваны. Проверка достаточности "
                   "требует текст обоих описаний и наблюдаемое имя или ник.")
    if not features:
        st.info("Выберите хотя бы один признак.")
        return
    try:
        with st.spinner("Сравнение моделей…"):
            fitted, report, curves = lab_results(challenge, features, bounds, guard)
    except (OSError, ValueError, KeyError, TypeError, SystemExit):
        st.error("Не удалось проверить выборку. Восстановите исходные CSV в tests/fixtures и повторите опыт.")
        return
    test, models = fitted
    st.dataframe([{"Алгоритм": name, "F1": percent(m["f1"]), "Precision": percent(m["precision"]),
                   "Recall": percent(m["recall"]), "Покрытие": percent(m["coverage_known"]),
                   "FP": m["fp"], "Отказы без метки": f'{m["refusals_unknown"]}/{m["unknown_labels"]}',
                   "ROC AUC": m["auc"]} for name, m in report["methods"].items()],
                 hide_index=True, width="stretch")
    st.caption("Покрытие — доля размеченных пар с решением. Полнота учитывает все положительные "
               "пары. ROC рассчитана по исходным баллам всех размеченных пар до отказов.")
    if "changes" in report:
        st.subheader("Что изменилось")
        st.caption("Текущие показатели минус исходные на том же тесте. В исходном опыте включены все "
                   "признаки и проверка данных, границы отказа — 35 и 65. Рост числа ложных совпадений нежелателен.")
        st.dataframe(report["changes"], hide_index=True, width="stretch")
    selected = st.selectbox("Модель для разбора", METHODS, key="lab_model")
    col1, col2 = st.columns(2)
    with col1:
        st.subheader("Матрица решений")
        matrix = [[sum(c["label"] == label and c[selected] == outcome for c in report["cases"])
                   for outcome in ("match", "different", "abstained")] for label in (1, 0, None)]
        heat = go.Figure(go.Heatmap(z=matrix, x=["Совпали", "Разные", "Отказ"],
                                    y=["Один", "Разные", "Без метки"], texttemplate="%{z}",
                                    colorscale=["#193047", "#178573"], showscale=False,
                                    hovertemplate="Эталон %{y} · %{x} · %{z}<extra></extra>"))
        heat.update_yaxes(autorange="reversed")
        st.plotly_chart(style_chart(heat, 300), width="stretch")
    with col2:
        st.subheader("ROC-кривые")
        fig = go.Figure()
        fig.add_scatter(x=[0, 1], y=[0, 1], mode="lines", line=dict(dash="dot", color="#789"), showlegend=False)
        for name, (x, y) in curves.items():
            fig.add_scatter(x=x, y=y, name=name, mode="lines", line=dict(width=4 if name == selected else 2))
        fig.update_layout(xaxis_title="Доля ложных совпадений", yaxis_title="Полнота")
        style_chart(fig, 335)
        fig.update_layout(legend=dict(x=0, y=1.05, yanchor="bottom", font=dict(size=11)),
                          margin=dict(t=65))
        st.plotly_chart(fig, width="stretch")
    st.subheader("Разбор решения")
    i = st.selectbox("Пара", range(len(test)), key=f"lab_pair_{challenge}",
                     format_func=lambda j: f"№ {j+1} · {test[j]['profile']['first_name']} / "
                                           f"{test[j]['account']['display_name'] or '—'}")
    case = report["cases"][i]
    scores, effects = models[selected]
    truth = {1: "Один человек", 0: "Разные люди", None: "Не установлено"}[case["label"]]
    st.write(f"Эталон — {truth}. Решение — {OUTCOME_NAMES[case[selected]]}. Балл — {scores[i]*100:.1f} из 100.")
    if guard and case["gap"]:
        st.warning(case["gap"])
    elif case[selected] == "abstained":
        st.info("Балл попал в зону отказа.")
    for col, obj, key in zip(st.columns(2), (test[i]["profile"], test[i]["account"]),
                             ("username", "observed_username")):
        col.text(obj[key] or "—")
        col.write(obj["bio"] or "Описание отсутствует")
    st.caption("Влияние признака — изменение балла при сравнении с той же парой, где один признак "
               "заменён средним по обучающей выборке. Эффекты не складываются.")
    st.dataframe([{"Признак": NAMES[k], "Значение": test[i]["features"][k],
                   "Влияние на балл": round(float(delta) * 100, 2)}
                  for k, delta in sorted(zip(features, effects[i]), key=lambda v: -abs(v[1]))],
                 hide_index=True, width="stretch")
    pdf_download("Скачать результаты лаборатории", experiment_pdf, "laboratory.pdf", report)
