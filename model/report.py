"""Metrics, paired market comparisons, and calibration figures."""

from datetime import datetime, timezone
from pathlib import Path

from .market import DRAFT_CUTOFF, MAX_PAIR_SKEW_SECONDS, MAX_QUOTE_AGE_SECONDS, START_TIME_PROXY
from .training import calibration_bins, metrics, paired_brier_interval, star_profile

DRAFT_ABLATION = "team_plus_draft"
MODEL_LABELS = {
    "players_draft": "A · Игроки + драфт",
    "draft_only": "B · Только драфт",
    "team_baseline": "Только Glicko",
    "polymarket": "Polymarket",
    DRAFT_ABLATION: "Glicko + признаки драфта",
}
MODEL_COLORS = {
    "players_draft": "#126b65",
    "draft_only": "#ac5319",
    "team_baseline": "#4c5c95",
    "polymarket": "#8f3767",
}
MODEL_NAMES = ("players_draft", "draft_only", "team_baseline")
MIN_DRAWN_BIN_N = 20


def summarize(raw_predictions: list[dict], folds: list[dict], quotes: dict[int, dict]) -> dict:
    overall = score_cohort(raw_predictions, MODEL_NAMES)
    market = {}
    for cohort in (DRAFT_CUTOFF, START_TIME_PROXY):
        rows = [
            {**row, "polymarket": quotes[row["match_id"]]["probability"]}
            for row in raw_predictions
            if row["match_id"] in quotes and quotes[row["match_id"]]["cohort"] == cohort
        ]
        market[cohort] = score_cohort(rows, (*MODEL_NAMES, "polymarket"))
        market[cohort]["paired_brier_a_minus_market"] = paired_brier_interval(rows, "players_draft", "polymarket")
    return {
        "overall": overall,
        "folds": folds,
        "market": market,
        "brier_vs_team": {
            name: paired_brier_interval(raw_predictions, name, "team_baseline")
            for name in ("players_draft", "draft_only")
        },
        "draft_ablation": {
            "metrics": metrics([row["outcome"] for row in raw_predictions],
                               [row[DRAFT_ABLATION] for row in raw_predictions]),
            "brier_vs_team": paired_brier_interval(raw_predictions, DRAFT_ABLATION, "team_baseline"),
        },
        "stars": star_profile(raw_predictions),
        "max_quote_age_seconds": MAX_QUOTE_AGE_SECONDS,
        "max_pair_skew_seconds": MAX_PAIR_SKEW_SECONDS,
    }


def score_cohort(rows: list[dict], names: tuple[str, ...]) -> dict:
    outcomes = [row["outcome"] for row in rows]
    times = [row.get("prediction_time", row["start_time"]) for row in rows]
    return {
        "n": len(rows),
        "first_match_at": min(times, default=None),
        "last_match_at": max(times, default=None),
        "metrics": {name: metrics(outcomes, [row[name] for row in rows]) for name in names},
        "calibration": {
            name: calibration_bins(outcomes, [row[name] for row in rows]) for name in names
        },
    }


def period(cohort: dict) -> str:
    if not cohort["n"]:
        return "выборка пуста"
    return f"{utc_date(cohort['first_match_at'])} — {utc_date(cohort['last_match_at'])} UTC"


def utc_date(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).date().isoformat()


def table(cohort: dict) -> list[str]:
    lines = ["| Модель | N | Accuracy | Brier | Log loss |", "| --- | ---: | ---: | ---: | ---: |"]
    for name, row in cohort["metrics"].items():
        if row["n"]:
            values = f"{row['accuracy']:.2%} | {row['brier']:.5f} | {row['log_loss']:.5f}"
        else:
            values = "— | — | —"
        lines.append(f"| {MODEL_LABELS[name]} | {row['n']} | {values} |")
    return lines


def brier_comment(name: str, interval: dict) -> str:
    difference, lower, upper = (interval[key] for key in ("difference", "lower", "upper"))
    if difference is None:
        return f"- {MODEL_LABELS[name]}. Карт для парной оценки нет."
    uncertainty = f", 95% ДИ [{lower:+.5f}, {upper:+.5f}]" if lower is not None else ""
    if difference >= 0:
        conclusion = "Снижения Brier loss в этой выборке нет."
    elif upper is None or upper >= 0:
        conclusion = "Оценка ниже. Убедительное улучшение по этой выборке не установлено."
    else:
        conclusion = "Brier loss ниже, весь доверительный интервал лежит ниже нуля."
    return f"- {MODEL_LABELS[name]}. ΔBrier {difference:+.5f}{uncertainty}. {conclusion}"


def write_report(summary: dict, data: dict, path: Path) -> None:
    overall = summary["overall"]
    exact, proxy = (summary["market"][key] for key in (DRAFT_CUTOFF, START_TIME_PROXY))
    lines = [
        "# PickerBot · Walk-forward бэктест", "",
        f"Срез данных {datetime.fromtimestamp(data['as_of'], timezone.utc):%Y-%m-%d %H:%M} UTC. "
        f"В архиве {data['archive_n']} карт. Доступны для оценки с задержкой результата {data['eligible_n']}.",
        f"Будущие относительно обучения отрезки охватывают {period(overall)}, всего {overall['n']} карт.",
        "Обучение использует расширяющееся окно. Platt-калибровка обучается на отдельном предыдущем окне.",
        "При расчёте признаков используется только история, допустимая к суточному срезу. "
        "Результат попадает в историю через 24 часа после оценочного конца карты.",
        "Фактические линии и фарм новой карты отсутствуют во входах. Исторический фарм помогает оценить позиции.", "",
        "## Все тестовые карты", "",
        *table(overall), "",
        "ΔBrier рассчитывается относительно командного Glicko. Меньшее значение лучше. "
        "Доверительный интервал получен парной повторной выборкой серий.", "",
        *[brier_comment(name, interval) for name, interval in summary["brier_vs_team"].items()], "",
        "### Что даёт добавление драфта к рейтингу", "",
        "Для диагностики на тех же картах протестировали Glicko с добавлением признаков модели B. "
        "Эта версия используется только в бэктесте.", "",
        *table({"metrics": {DRAFT_ABLATION: summary["draft_ablation"]["metrics"]}}), "",
        brier_comment(DRAFT_ABLATION, summary["draft_ablation"]["brier_vs_team"]), "",
        "## Polymarket на тех же картах", "",
        f"Подтверждённое время конца драфта и цены по обоим исходам доступны для **{exact['n']}** карт.",
    ]
    if exact["n"]:
        lines += ["", *table(exact)]
    lines += [
        "", f"Отдельная выборка по `start_time` OpenDota охватывает {period(proxy)}, N = {proxy['n']}.",
        "Для каждого исхода взята последняя цена не позднее этой отметки, с давностью до 10 минут. "
        "Интервал между двумя наблюдениями не превышает минуты. "
        "Цены нормализованы по сумме двух исходов. Положение `start_time` относительно последнего пика не подтверждено.", "",
        *table(proxy), "",
        "## Звёзды модели A", "",
        "Границы выбраны по квантилям уверенности на будущих относительно обучения картах. "
        "Частота правильных прогнозов рассчитана по фактическим результатам этих карт.", "",
        "| Звёзды | Нижняя граница уверенности | Сбывается из 100 | N |",
        "| ---: | ---: | ---: | ---: |",
    ]
    for band in summary["stars"]["bands"]:
        accuracy = "мало данных" if band["low_sample"] else f"{100 * band['accuracy']:.1f}"
        lines.append(f"| {band['stars']} | {band['lower']:.2%} | {accuracy} | {band['n']} |")
    lines += [
        "", "## Временные отрезки", "",
        "| Шаг | Обучение N | Калибровка N | Тест N | Начало теста UTC | До UTC, не включая |",
        "| ---: | ---: | ---: | ---: | --- | --- |",
    ]
    for fold in summary["folds"]:
        lines.append(
            f"| {fold['fold']} | {fold['train_n']} | {fold['calibration_n']} | {fold['test_n']} | "
            f"{utc_date(fold['test_start'])} | {utc_date(fold['test_end'])} |"
        )
    fallback = [
        f"{fold['fold']} · {MODEL_LABELS[name]} ({method})"
        for fold in summary["folds"]
        for name, method in fold["calibration_methods"].items() if method != "platt"
    ]
    if fallback:
        lines += ["", "Особые случаи калибровки по шагам и моделям. " + ", ".join(fallback) + "."]
    lines += ["", "[График калибровки](calibration.png)", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def plot_calibration(summary: dict, path: Path) -> None:
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    series = [("Все тестовые карты", summary["overall"])]
    proxy = summary["market"][START_TIME_PROXY]
    exact = summary["market"][DRAFT_CUTOFF]
    if proxy["n"]:
        series.append(("Рыночная выборка у start_time", proxy))
    if exact["n"]:
        series.append(("Рыночная выборка на конец драфта", exact))
    figure = Figure(figsize=(5.4 * len(series), 4.9), layout="constrained")
    FigureCanvasAgg(figure)
    axes = figure.subplots(1, len(series), squeeze=False)[0]
    for axis, (title, cohort) in zip(axes, series):
        axis.set(xlim=(0, 1), ylim=(0, 1), aspect="equal",
                 title=f"{title} · N = {cohort['n']}",
                 xlabel="Средняя оценка победы Radiant", ylabel="Доля побед Radiant")
        axis.grid(alpha=0.2)
        axis.plot((0, 1), (0, 1), color="#667078", linestyle="--", linewidth=1)
        for name, bins in cohort["calibration"].items():
            used = [point for point in bins if point["n"]]
            if not used:
                continue
            dense = [point for point in used if point["n"] >= MIN_DRAWN_BIN_N]
            sparse = [point for point in used if point["n"] < MIN_DRAWN_BIN_N]
            color = MODEL_COLORS[name]
            axis.plot([point["mean_probability"] for point in dense],
                      [point["win_rate"] for point in dense],
                      color=color, linewidth=1.5, label=MODEL_LABELS[name])
            for points, fill in ((dense, color), (sparse, "none")):
                axis.scatter([point["mean_probability"] for point in points],
                             [point["win_rate"] for point in points],
                             facecolors=fill, edgecolors=color,
                             s=[12 + 2.4 * point["n"] ** 0.5 for point in points], zorder=3)
        axis.legend(loc="upper left", fontsize=8, framealpha=0.9)
        axis.text(0.5, -0.18, f"Размер точки зависит от N. Пустая точка · N < {MIN_DRAWN_BIN_N}",
                  ha="center", transform=axis.transAxes, fontsize=8, color="#414952")
    figure.suptitle("Калибровка вероятностей · walk-forward", fontsize=15, fontweight="semibold")
    figure.savefig(path, dpi=145, facecolor="white")
