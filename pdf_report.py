"""Local PDF export for profile cards and experimental results."""
from __future__ import annotations

from html import escape
from io import BytesIO
from pathlib import Path
from threading import Lock

from local_identity_review import format_review


METHOD_NAMES = {"rules": "Правила", "trained": "Обучаемый классификатор", "qwen": "Qwen3-8B"}
OUTCOME_NAMES = {"match": "Совпадение", "different": "Разные люди",
                 "abstained": "Недостаточно данных", "error": "Ошибка"}

_FONT_LOCK = Lock()


def _report(title, build):
    from matplotlib import get_data_path
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    fonts = Path(get_data_path()) / "fonts" / "ttf"
    with _FONT_LOCK:
        if "ReportSans" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("ReportSans", str(fonts / "DejaVuSans.ttf")))
            pdfmetrics.registerFont(TTFont("ReportSansBold", str(fonts / "DejaVuSans-Bold.ttf")))

    navy = colors.HexColor("#142b36")
    teal = colors.HexColor("#157969")
    styles = {
        "title": ParagraphStyle("title", fontName="ReportSansBold", fontSize=21,
                                leading=27, textColor=navy, spaceAfter=15),
        "heading": ParagraphStyle("heading", fontName="ReportSansBold", fontSize=12,
                                  leading=17, textColor=teal, spaceBefore=12, spaceAfter=5,
                                  keepWithNext=True),
        "table_heading": ParagraphStyle("table_heading", fontName="ReportSansBold", fontSize=12,
                                        leading=17, textColor=teal, spaceBefore=12, spaceAfter=5),
        "body": ParagraphStyle("body", fontName="ReportSans", fontSize=9,
                               leading=14, textColor=navy, spaceAfter=6, splitLongWords=True),
        "cell": ParagraphStyle("cell", fontName="ReportSans", fontSize=7.8, leading=11,
                               textColor=navy, splitLongWords=True),
    }
    output = BytesIO()
    document = SimpleDocTemplate(output, pagesize=A4, leftMargin=43, rightMargin=43,
                                 topMargin=43, bottomMargin=43, title=title)
    story = []

    def paragraph(value, style="body"):
        text = "".join(c for c in str(value) if c.isprintable() or c in "\n\t")
        return Paragraph(escape(text).replace("\n", "<br/>") or "—", styles[style])

    def add(value, style="body"):
        story.append(paragraph(value, style))

    def table(rows, widths, *, heading=None):
        result = Table([[paragraph(cell, "cell") for cell in row] for row in rows],
                       colWidths=widths, repeatRows=1, hAlign="LEFT")
        result.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#d8ebe7")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f1f5f7")]),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
        ]))
        if heading:
            story.append(KeepTogether([paragraph(heading, "table_heading"), result]))
        else:
            story.append(result)
        story.append(Spacer(1, 8))

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#c4d3d8"))
        canvas.line(43, 34, A4[0] - 43, 34)
        canvas.setFont("ReportSans", 8)
        canvas.setFillColor(navy)
        canvas.drawString(43, 21, "Локальная OSINT-система")
        canvas.drawRightString(A4[0] - 43, 21, str(doc.page))
        canvas.restoreState()

    add(title, "title")
    build(add, table)
    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()


def percent(value):
    return "—" if value is None else f"{100 * value:.1f}%"


def experiment_pdf(report: dict) -> bytes:
    def build(add, table):
        add("Синтетические данные" if report.get("synthetic_only") else "Размеченные данные")
        add(f"Всего пар: {report['rows_total']}. SHA-256 набора: {report['data_sha256']}.")
        if "lab" in report:
            lab = report["lab"]
            check = "включена" if lab["guard"] else "выключена"
            add(f"Тест {lab['test']}. Границы {lab['low']:.2f} и {lab['high']:.2f}. "
                f"Проверка достаточности данных {check}.")
            add("Признаки — " + ", ".join(lab["features"]))
            add("SHA-256 набора для обучения — " + report["train_sha256"])
        add("Сравнение методов", "heading")
        rows = [["Метод", "TP", "FP", "TN", "FN", "Отказы", "Ошибки", "F1", "Покрытие"]]
        for key, m in report["methods"].items():
            name = report["classifier"] if key == "trained" else METHOD_NAMES.get(key, key)
            rows.append([name, m["tp"], m["fp"], m["tn"], m["fn"], m["refusals_known"],
                         m["errors_known"], percent(m["f1"]), percent(m["coverage_known"])])
        table(rows, [125, 33, 33, 33, 33, 48, 52, 49, 61])
        add("Отказы и ошибки учитываются отдельно. Полнота использует все положительные "
            "размеченные пары. Результаты синтетического теста ограничены его сценариями.")
        if "lab" in report:
            rows = [["Метод", "Precision", "Recall", "ROC AUC", "Отказы без метки"]]
            for key, m in report["methods"].items():
                rows.append([key, percent(m["precision"]), percent(m["recall"]), m["auc"],
                             f'{m["refusals_unknown"]} / {m["unknown_labels"]}'])
            table(rows, [125, 80, 80, 80, 140])
            if report.get("changes"):
                add("Изменения относительно исходных настроек", "heading")
                add("Тот же тест со всеми признаками, проверкой данных и границами 35 и 65. "
                    "Разность равна текущему значению за вычетом исходного.")
                changes = report["changes"]
                table([list(changes[0])] + [list(row.values()) for row in changes], [128, 95, 119, 160])
        else:
            rows = [["Метод", "Precision", "Recall", "Отказы без метки", "Ошибки без метки"]]
            for key, m in report["methods"].items():
                name = report["classifier"] if key == "trained" else METHOD_NAMES.get(key, key)
                rows.append([name, percent(m["precision"]), percent(m["recall"]),
                             f'{m["refusals_unknown"]} / {m["unknown_labels"]}', m["errors_unknown"]])
            table(rows, [125, 70, 65, 120, 122], heading="Точность, полнота и пары без эталона")
            if "qwen" in report["methods"]:
                qwen = report["methods"]["qwen"]
                elapsed = [qwen["first_pair_seconds"], *qwen["subsequent_pair_seconds"]]
                add("Локальная модель Qwen3-8B", "heading")
                add(f'Определённых ответов на размеченных парах — '
                    f'{sum(qwen[k] for k in ("tp", "tn", "fp", "fn"))} из {qwen["known_labels"]}. '
                    f'Первая пара с загрузкой — {elapsed[0]:.1f} с. '
                    f'Суммарное время по {len(elapsed)} парам — {sum(elapsed):.1f} с.')
                add("Время взято из сохранённого прогона. Если сведений недостаточно, "
                    "обработка может завершиться до генерации ответа.")
        methods = list(report["methods"])
        names = [report["classifier"] if key == "trained" else METHOD_NAMES.get(key, key) for key in methods]
        rows = [["Пара", "Метка", *names]]
        for case in report["cases"]:
            label = {1: "Один", 0: "Разные", None: "Неизвестно"}[case["label"]]
            rows.append([case["pair"], label] +
                        [OUTCOME_NAMES.get(case.get(key), "—") for key in methods])
        table(rows, [50, 75] + [380 / len(methods)] * len(methods),
              heading="Результаты тестовых пар")
    return _report("Оценка сопоставления профилей", build)


def profile_pdf(data: dict, *, synthetic: bool = False) -> bytes:
    def build(add, table):
        profile = data["profile"]
        add("Синтетический демонстрационный профиль" if synthetic else "Снимок локальной карточки")
        add(profile.get("first_name") or "Имя отсутствует", "heading")
        add(f"Ник: {profile.get('username') or '—'}")
        add(profile.get("bio") or "Описание отсутствует")
        if not synthetic:
            add(f"OSINT-балл: {profile.get('osint_score', 0)} из 100 (полнота цифрового следа).")
        add("Площадки и основания", "heading")
        for account in data["social_accounts"]:
            add(account.get("site_name") or "Площадка", "heading")
            add(account.get("profile_url") or "—")
            if account.get("identity_verdict") == "insufficient_evidence":
                add("Недостаточно данных для вывода. Нужна ручная проверка.")
            elif account.get("confidence_score") is not None:
                add(f"Рейтинг сходства: {account['confidence_score']} из 100")
            status = {"confirmed": "Подтверждено вручную", "rejected": "Отклонено вручную",
                      "pending": "Ожидает проверки"}.get(account.get("review_status"), "—")
            add(status)
            for source in account.get("discoveries", []):
                add(f"Источник: {source['source']} · {source['checked_at']}")
            if account.get("qwen_review"):
                add(format_review(account["qwen_review"]))
            elif account.get("demo_outcomes"):
                add(account["demo_outcomes"])
            if account.get("match_reasons"):
                add(account["match_reasons"])
        if not data["social_accounts"]:
            add("Внешние аккаунты отсутствуют.")
        add("Группы", "heading")
        for group in data.get("groups", []):
            add(group["group_name"])
        add("Рейтинг сходства и заключение модели отражают доступные свидетельства. "
            "Окончательное подтверждение зависит от независимой проверки.")
    return _report("Карточка цифрового профиля", build)

def anonymous_pdf(data: dict) -> bytes:
    """Only derived integer totals. Never pass free text or identifiers to the PDF."""
    def build(add, table):
        accounts = data["social_accounts"]
        add("Сводка без персональных полей", "heading")
        rows = [["Показатель", "Количество"], ["Группы", len(data.get("groups", []))],
                ["Кандидаты", len(accounts)]]
        for status, title in (("confirmed", "Подтверждено вручную"),
                              ("rejected", "Отклонено вручную"), ("pending", "Ожидает проверки")):
            rows.append([title, sum(a.get("review_status", "pending") == status for a in accounts)])
        rows.append(["Недостаточно данных у модели",
                     sum(a.get("identity_verdict") == "insufficient_evidence" for a in accounts)])
        table(rows, [350, 150])
        add("Учтены только агрегированные показатели одной карточки. Статус ручной проверки "
            "учитывается отдельно от оценки модели.")
    return _report("Обезличенный отчёт", build)


def pair_pdf(data: dict) -> bytes:
    def build(add, table):
        add(f"Синтетическая пара № {data['number']} · {data['scenario']}")
        add(data["dataset"])
        table([["Поле", "Telegram", data["platform"]], *data["fields"]], [82, 210, 210])
        add("Эталон — " + data["truth"], "heading")
        table([["Метод", "Решение", "Сверка с эталоном"], *data["outcomes"]], [160, 165, 177])
        add(data["note"])
        add("Ответы взяты из сохранённого эксперимента. Данные вымышлены. "
            "Оценка на реальных профилях требует отдельной проверки.")
        add("SHA-256 набора — " + data["sha"])
    return _report("Сравнение профилей", build)


HOLDOUT_NAMES = {"nickname": "Точный ник", "rules": "Правила",
                 "logistic": "LogisticRegression", "qwen": "Qwen3-8B"}


def interval_text(estimate):
    if not estimate:
        return "—"
    low, high = estimate["wilson95"]
    return f"{percent(low)} – {percent(high)}"


def holdout_pdf(report: dict) -> bytes:
    def build(add, table):
        add(f"Источник — {report['origin']}. Всего пар — {report['pairs']}, "
            f"с эталоном — {report['known']}, без метки — {report['pairs'] - report['known']}.")
        add(f"Наблюдаемый ник есть у {report['observed_usernames']} внешних профилей. "
            f"Минимальную проверку полноты не прошли {report['insufficient_inputs']} пар.")
        results = [["Метод", "TP", "FP", "TN", "FN", "Отказы", "Сбои", "F1", "Покрытие"]]
        estimates = [["Метод", "Решения", "Интервал покрытия", "Precision", "Интервал Precision"]]
        for key, stats in report["methods"].items():
            name = HOLDOUT_NAMES[key]
            cover = stats["estimates"]["coverage"]
            results.append([name, stats["tp"], stats["fp"], stats["tn"], stats["fn"],
                            stats["refusals_known"], stats["errors_known"],
                            percent(stats["f1"]), percent(stats["coverage_known"])])
            estimates.append([name, f'{cover["count"]} / {cover["total"]}', interval_text(cover),
                              percent(stats["precision"]), interval_text(stats["estimates"]["precision"])])
        table(results, [115, 33, 33, 33, 33, 52, 48, 52, 66], heading="Решения на размеченных парах")
        table(estimates, [115, 62, 116, 88, 123], heading="Интервалы Уилсона, 95%")
        add("Покрытие — доля определённых решений. Precision — доля верных среди предсказанных "
            "совпадений. Прочерк означает, что таких прогнозов не было. Отказы по положительным "
            "парам снижают полноту и F1.")
        unknown = [["Метод", "Совпадение", "Различие", "Отказ", "Сбой"]]
        for key, stats in report["methods"].items():
            unknown.append([HOLDOUT_NAMES[key], stats["unknown_decisions"]["match"],
                            stats["unknown_decisions"]["different"], stats["refusals_unknown"],
                            stats["errors_unknown"]])
        table(unknown, [115, 103, 103, 90, 90], heading="Пары без эталона")
        if report["origin"] == "synthetic":
            if report.get("prompt_version") == 4:
                add("Версия 4 требовала прямую ссылку на GitHub. Все карточки относятся к Example.")
            elif report.get("prompt_version") == 5:
                add("Версия 5 учитывает ссылки на другие площадки. В 16 сценариях прямых ссылок нет, "
                    "поэтому сильное совпадение исключено.")
            add("Сценарии вымышлены. Интервалы показывают неопределённость при условии независимых "
                "испытаний. Перенос результатов на реальных людей не проверен.")
        add("SHA-256 прогнозов — " + report["predictions_sha256"])
    return _report("Проверка сопоставления профилей", build)
