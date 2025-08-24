from fastapi import FastAPI, HTTPException, Header
from typing import Optional
import pandas as pd
import numpy as np
import os
from .settings import EXCEL_PATH, API_KEY

app = FastAPI(title="Excel REST API", version="1.0")

def _require_key(x_api_key: Optional[str]):
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing API key")

def _ensure_workbook_exists():
    if not os.path.exists(EXCEL_PATH):
        df = pd.DataFrame()
        with pd.ExcelWriter(EXCEL_PATH, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="Sheet1")

def _load_workbook() -> dict:
    _ensure_workbook_exists()
    try:
        wb = pd.read_excel(EXCEL_PATH, sheet_name=None, engine="openpyxl")
        return {k: v.replace({np.nan: None}) for k, v in wb.items()}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to read Excel: {e}")

def _df_to_records(df: pd.DataFrame):
    return df.to_dict(orient="records")

@app.get("/health")
def health():
    return {"ok": True, "excel_path": EXCEL_PATH}

@app.get("/sheets")
def list_sheets(x_api_key: Optional[str] = Header(default=None)):
    _require_key(x_api_key)
    wb = _load_workbook()
    return sorted(wb.keys())

@app.get("/sheet/{name}")
def get_sheet(name: str, x_api_key: Optional[str] = Header(default=None)):
    _require_key(x_api_key)
    wb = _load_workbook()
    if name not in wb:
        raise HTTPException(status_code=404, detail=f"Sheet '{name}' not found")
    return _df_to_records(wb[name])

@app.get("/summary")
def summary(x_api_key: Optional[str] = Header(default=None)):
    _require_key(x_api_key)
    wb = _load_workbook()
    meta = {}
    for name, df in wb.items():
        info = {
            "rows": int(df.shape[0]),
            "columns": list(map(str, df.columns)),
        }
        numeric_cols = df.select_dtypes(include=["number"]).columns.tolist()
        if numeric_cols:
            info["numeric_sums"] = df[numeric_cols].sum(numeric_only=True).to_dict()
        meta[name] = info
    return meta