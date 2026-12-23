"""Optional web UI (streamlit run app_streamlit.py).

The form has exactly two inputs - a dataset and a request - so the user can only
talk to the main agent. Executors are not listed, selectable or callable here.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from report_agent.orchestrator import generate_report

st.set_page_config(page_title="Analytical report agent", layout="wide")
st.title("Analytical report agent")
st.caption("Upload a CSV and describe the report you need. The agent plans and runs the analysis and research itself.")

default_csv = Path("data/energy_deu_fra_pol_2010_2023.csv")
upload = st.file_uploader("Dataset (CSV)", type=["csv"])
request = st.text_area(
    "What should the report answer?",
    height=140,
    placeholder="Compare the structure of electricity generation in Germany, France and Poland from 2010 to 2023 ...",
)

if st.button("Generate report", type="primary", disabled=not request.strip()):
    if upload is not None:
        tmp = Path(tempfile.mkdtemp()) / upload.name
        tmp.write_bytes(upload.getvalue())
        data_path = tmp
    elif default_csv.exists():
        data_path = default_csv
    else:
        st.error("Upload a CSV file first.")
        st.stop()
    with st.spinner("Working: planning, analysing data, researching sources, writing the report ..."):
        outcome = generate_report(request, data_path, out_dir="runs", echo=False)
    st.success(outcome.final_message or outcome.status)
    if outcome.report_html:
        html = outcome.report_html.read_text(encoding="utf-8")
        st.download_button("Download HTML report", html, file_name="report.html", mime="text/html")
        components.html(html, height=900, scrolling=True)
    st.caption(f"Run {outcome.run_id} · log: {outcome.log_path}")
