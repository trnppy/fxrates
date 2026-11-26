import os
import sqlite3
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")  # Headless backend for servers
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from flask import Flask, request
from werkzeug.middleware.proxy_fix import ProxyFix

DATABASE = "/fxrates.db"
STATIC_DIR = "static"
ALLOWED_CURRENCIES = ("eur", "ils", "inr", "rsd", "twd")

# Budget reference rates: 1 LC = $x
BUDGET_RATES = {
    "eur": {2024: 1.1039, 2025: 1.03520, 2026: 1.17500},
    "inr": {2024: 0.0120, 2025: 0.0017, 2026: 0.0111},
    "twd": {2024: 0.0326, 2025: 0.0305, 2026: 0.0319},
    "ils": {2024: 0.2778, 2025: 0.2748, 2026: 0.3138},
    "rsd": {2024: 0.0095, 2025: 0.0089, 2026: 0.0101},
}

os.makedirs(STATIC_DIR, exist_ok=True)


def is_favorable(actual_rate, budget_rate):
    # Lower 1 LC = USD is favorable; flip to >= if higher is favorable.
    return actual_rate <= budget_rate


def generate_plot(currency: str):
    with sqlite3.connect(f"file:{DATABASE}?mode=ro", uri=True) as conn:
        df = pd.read_sql_query(
            "SELECT date, rate FROM exchange_rates WHERE currency = ? ORDER BY date ASC",
            conn,
            params=(currency,),
        )

    if df.empty:
        return False

    dates = pd.to_datetime(df["date"])
    rates = df["rate"].to_numpy(dtype=float)
    years = dates.dt.year.to_numpy()
    budgets = BUDGET_RATES.get(currency, {})

    fig, ax = plt.subplots(figsize=(15, 5))

    fav_legend_added = False
    unfav_legend_added = False
    unbudgeted_legend_added = False
    budget_legend_added = set()

    for year in np.unique(years):
        mask = years == year
        y_dates = dates[mask]
        y_rates = rates[mask]
        budget_rate = budgets.get(int(year))

        if budget_rate is not None:
            budget_label = f"Budget {year} ({budget_rate:.5f})"
            ax.hlines(
                y=budget_rate,
                xmin=y_dates.iloc[0],
                xmax=y_dates.iloc[-1],
                linestyles="--",
                linewidth=2,
                label=budget_label if budget_label not in budget_legend_added else None,
            )
            budget_legend_added.add(budget_label)
            ax.text(y_dates.iloc[-1], budget_rate, f"  {year}: {budget_rate:.5f}", va="bottom")

            fav_mask = y_rates <= budget_rate
            unfav_mask = ~fav_mask

            if fav_mask.any():
                ax.fill_between(
                    y_dates, y_rates, budget_rate, where=fav_mask,
                    interpolate=True, alpha=0.18, color="green"
                )
            if unfav_mask.any():
                ax.fill_between(
                    y_dates, y_rates, budget_rate, where=unfav_mask,
                    interpolate=True, alpha=0.18, color="red"
                )

        # Build line segments vectorized for the year
        if len(y_rates) > 1:
            x_num = matplotlib.dates.date2num(y_dates)
            points = np.column_stack([x_num, y_rates]).reshape(-1, 1, 2)
            segments = np.concatenate([points[:-1], points[1:]], axis=1)

            if budget_rate is not None:
                seg_fav = np.array([is_favorable(r, budget_rate) for r in y_rates[1:]])
                colors = np.where(seg_fav, "green", "red")
                if seg_fav.any() and not fav_legend_added:
                    ax.plot([], [], color="green", linewidth=1.8, label="Actual (favorable)")
                    fav_legend_added = True
                if (~seg_fav).any() and not unfav_legend_added:
                    ax.plot([], [], color="red", linewidth=1.8, label="Actual (unfavorable)")
                    unfav_legend_added = True
            else:
                colors = "blue"
                if not unbudgeted_legend_added:
                    ax.plot([], [], color="blue", linewidth=1.8, label="Actual")
                    unbudgeted_legend_added = True

            lc = LineCollection(segments, colors=colors, linewidths=1.8, zorder=2)
            ax.add_collection(lc)

    latest_year = int(years[-1])
    latest_rate = float(rates[-1])
    if latest_year in budgets:
        latest_budget = budgets[latest_year]
        variance_pct = ((latest_rate - latest_budget) / latest_budget) * 100
        status = "Favorable" if is_favorable(latest_rate, latest_budget) else "Unfavorable"
        title_suffix = f" | Latest vs {latest_year} Budget: {variance_pct:+.2f}% ({status})"
    else:
        title_suffix = " | No budget configured for latest year"

    ax.set_title(f"{currency.upper()} to USD - Fx Movement Over Time{title_suffix}")
    ax.set_xlabel("Date")
    ax.set_ylabel("Exchange Rate (1 LC = USD)")
    ax.grid(True)
    ax.legend()
    ax.autoscale_view()
    fig.tight_layout()
    fig.savefig(os.path.join(STATIC_DIR, f"{currency}.png"))
    plt.close(fig)
    return True


app = Flask(__name__, static_folder=STATIC_DIR)
app.wsgi_app = ProxyFix(app.wsgi_app)


@app.after_request
def set_secure_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self'"
    return response


@app.route("/fxplot")
def serve_all_fxplots():
    force_refresh = request.args.get("refresh") == "1"

    for currency in ALLOWED_CURRENCIES:
        out_path = os.path.join(STATIC_DIR, f"{currency}.png")
        if force_refresh or not os.path.exists(out_path):
            generate_plot(currency)

    parts = [
        "<html><head><title>Currency Plots</title></head><body>",
        "<h1>Exchange Rate Plots vs Budget</h1>",
        "<p>Green = favorable vs budget, Red = unfavorable vs budget</p>",
        "<p>Shaded area shows variance from the applicable yearly budget rate.</p>",
        "<p><a href='/fxplot?refresh=1'>Refresh charts</a></p>",
    ]

    for currency in ALLOWED_CURRENCIES:
        budget_text = ", ".join(
            f"{year}: {rate:.5f}"
            for year, rate in sorted(BUDGET_RATES.get(currency, {}).items())
        ) or "not configured"

        parts.append(
            f"<div><h2>{currency.upper()} (Budget rates: {budget_text})</h2>"
            f"<img src='/{STATIC_DIR}/{currency}.png' alt='{currency} plot' style='width:80%;'></div><hr>"
        )

    parts.append("</body></html>")
    return "".join(parts)


if __name__ == "__main__":
    for c in ALLOWED_CURRENCIES:
        generate_plot(c)
    app.run(debug=False, host="0.0.0.0", port=5000)

