"""Retail Sales Forecasting API.

FastAPI service that ingests historical sales CSV files, enriches them with a
GPT-2 based preprocessing pipeline and trains Prophet models to produce 3, 6
and 12 month sales forecasts for the WPF desktop client.
"""

__version__ = "1.1.0"
APP_NAME = "Retail Sales Forecasting"
