import streamlit as st
import requests
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd()))
from config.settings import settings

st.set_page_config(
    page_title="NEXUS AI | Command Centre",
    page_icon="⚡",
    layout="wide"
)

st.markdown("""
<style>
.stApp {
    background: #080b12;
    color: #e6edf7;
}
[data-testid="stSidebar"] {
    background: #0d1220;
    border-right: 1px solid #1d2b40;
}
h1, h2, h3 {
    color: #e6edf7 !important;
}
[data-testid="stMetric"] {
    background: linear-gradient(145deg, #111b2b, #0b1220);
    border: 1px solid #17334a;
    padding: 18px;
    border-radius: 12px;
}
[data-testid="stMetricValue"] {
    color: #00e5ff;
}
[data-testid="stMetricLabel"] {
    color: #91a5bd;
}
.stButton > button {
    background: #101c30;
    color: #00e5ff;
    border: 1px solid #00a9c7;
    border-radius: 8px;
}
hr {
    border-color: #1d2b40;
}
</style>
""", unsafe_allow_html=True)

st.title("⚡ NEXUS AI")
st.caption("AUTONOMOUS CRYPTO INTELLIGENCE | COMMAND CENTRE")

st.divider()

col1, col2, col3 = st.columns(3)

col1.metric(
    "Configured Paper Starting Balance",
    f"${settings.paper_starting_balance:,.2f}",
)
col2.metric("Trading Mode", settings.trading_mode.upper())
col3.metric("Live Trading", "DISABLED")

st.divider()

st.subheader("System Status")

try:
    response = requests.get(
    "http://127.0.0.1:8000/health",
    timeout=3
    )
    response.raise_for_status()
    health = response.json()
    st.success("NEXUS API: Connected")
    st.write("Backend status:", health["status"])
except requests.RequestException:
    st.warning("NEXUS API: Not connected. Start the backend to connect.")

st.divider()

st.subheader("Intelligence Agents")

agents = [
    ("Token Discovery", "Built"),
    ("Market Analyst", "Built"),
    ("Wallet Intelligence", "Built"),
    ("Arbitrage Engine", "Built"),
    ("Strategy Lab", "Coming soon"),
    ("Risk Command", "Coming soon"),
    ("Trade Executor", "Coming soon"),
    ("Performance Auditor", "Coming soon"),
]

for name, status in agents:
    st.write(f"{name} — {status}")

st.divider()
st.caption("NEXUS AI v0.1.0 | PAPER TRADING ONLY | LIVE EXECUTION DISABLED")
