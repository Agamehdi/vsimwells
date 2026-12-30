# Forecast Dashboard

Streamlit dashboard for well-level simulation results: rates and cumulatives in field and metric units, with case comparison.

## Files
- `app.py`: the dashboard
- `data_model.py`: reading, unit conversion, aggregation
- `requirements.txt`
- `.streamlit/config.toml`: theme and upload limit (optional; the app also runs without it)

No data is stored in the repository. GitHub also refuses files above 100 MB.

## Run
Local: `pip install -r requirements.txt`, then `streamlit run app.py`

Streamlit Cloud: New app, select the repository, main file `app.py`.

## Input
CSV, `.csv.gz`, `.zip` or `.parquet`, one or more files. Every `Case` becomes one line on the charts.

| Column | Meaning | Unit |
|---|---|---|
| item, DATE | well, date | |
| Case | case name (file name is used if missing) | |
| QOP, QWP, QGP | oil, water, gas rate | m³/d |
| QWI, QGI, QGLG | water injection, gas injection, gas lift | m³/d |
| COP ... CGLG | cumulatives, optional | m³, thousand m³ or million m³, detected |
| BHP, THP | pressures, optional | bar |

Optional second file: well groups, first column = well name, every other column becomes a filter.

## Plot builder
Add a column with a formula, choose any X axis and any Y axis, and see the cumulative over time.
Example: `QGP - QGI - 44.96 - 20 - QOP * 64` with gas in MMscf/d and oil in MMstb/d (64 in scf/stb).

- Allowed: `+ - * / ^ ( )`, `max(a, b)`, `min(a, b)`, `abs`, `sqrt`, `log`, `exp`, `if(QOP > 0, a, b)`.
- The formula runs on the total of the selected wells, per case. Fixed numbers are therefore subtracted once per case.
- Cumulative = value x days of each reported step, also when the chart is monthly or yearly.
- New columns also appear in Explorer, Data and checks, and the Excel file.
- Columns live until the page is reloaded. Save them to `custom_columns.json` and load that file next time.

## Rules
- 1 m³ = 6.28981 bbl = 35.31467 scf. Change them at the top of `data_model.py`.
- A rate belongs to the time step that ends on its date.
- Water cut and GOR are calculated from the summed rates, not averaged between wells.
- BHP and THP averages use flowing wells only; 0 and values of 1000 bar or more are ignored.
- Reservoir, platform and suffix are read from names such as `BAL78_PB05Y--_78`. Well type and status come from the volumes.
