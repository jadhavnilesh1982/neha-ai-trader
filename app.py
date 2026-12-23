import os
import json
from datetime import datetime, timedelta
import pandas as pd
import requests
import gradio as gr
from google import genai
from google.genai import types

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
DEFAULT_CLIENT_ID = "1106974573"
DEFAULT_DHAN_TOKEN = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()

# Telegram Alert Config (Render / Railway Environment Variables मध्ये सेट करा)
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

INDEX_CONFIG = {
    "NIFTY": {"sec_id": 13, "seg": "IDX_I", "nse_sym": "NIFTY", "step": 50, "lot": 65, "default_spot": 25867, "base_ltp": 155.0},
    "BANKNIFTY": {"sec_id": 25, "seg": "IDX_I", "nse_sym": "BANKNIFTY", "step": 100, "lot": 30, "default_spot": 64110, "base_ltp": 340.0},
    "SENSEX": {"sec_id": 51, "seg": "IDX_I", "nse_sym": None, "step": 100, "lot": 20, "default_spot": 84344, "base_ltp": 420.0},
}

def send_telegram_alert(message_html: str):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message_html,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        requests.post(url, json=payload, timeout=5)
    except Exception:
        pass


def fetch_spot_trend_ema_vwap(token, client_id, cfg):
    """Dhan 5-min intraday candles वरून EMA 9, EMA 21 आणि VWAP नुसार ट्रेंड काढतो."""
    default_res = {"trend": "UNKNOWN", "ema9": None, "ema21": None, "vwap": None}
    if not token or len(token) < 15:
        return default_res
    try:
        headers = {
            "access-token": token,
            "client-id": client_id,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        now = datetime.now()
        from_date = (now - timedelta(days=3)).strftime("%Y-%m-%d 09:15:00")
        to_date = now.strftime("%Y-%m-%d 15:30:00")
        payload = {
            "securityId": str(cfg["sec_id"]),
            "exchangeSegment": cfg["seg"],
            "instrument": "INDEX",
            "interval": "5",
            "fromDate": from_date,
            "toDate": to_date,
        }
        r = requests.post("https://api.dhan.co/v2/charts/intraday", headers=headers, json=payload, timeout=6)
        if r.status_code != 200:
            return default_res
        data = r.json()
        closes = data.get("close", [])
        highs = data.get("high", [])
        lows = data.get("low", [])
        vols = data.get("volume", [])
        if not closes or len(closes) < 25:
            return default_res

        df = pd.DataFrame({
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": vols if vols and len(vols) == len(closes) else [1.0] * len(closes),
        })
        df["ema9"] = df["close"].ewm(span=9, adjust=False).mean()
        df["ema21"] = df["close"].ewm(span=21, adjust=False).mean()
        tp = (df["high"] + df["low"] + df["close"]) / 3.0
        vol_sum = df["volume"].replace(0, 1.0).cumsum()
        df["vwap"] = (tp * df["volume"].replace(0, 1.0)).cumsum() / vol_sum

        last_c = float(df["close"].iloc[-1])
        ema9 = round(float(df["ema9"].iloc[-1]), 2)
        ema21 = round(float(df["ema21"].iloc[-1]), 2)
        vwap = round(float(df["vwap"].iloc[-1]), 2)

        if last_c > vwap and ema9 > ema21:
            trend = "UPTREND"
        elif last_c < vwap and ema9 < ema21:
            trend = "DOWNTREND"
        else:
            trend = "SIDEWAYS"

        return {"trend": trend, "ema9": ema9, "ema21": ema21, "vwap": vwap}
    except Exception:
        return default_res


def fetch_nse_fallback_spot(nse_sym):
    if not nse_sym:
        return None
    try:
        s = requests.Session()
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://www.nseindia.com/"
        }
        s.get("https://www.nseindia.com", headers=headers, timeout=4)
        r = s.get("https://www.nseindia.com/api/allIndices", headers=headers, timeout=5)
        if r.status_code == 200:
            target = "NIFTY 50" if nse_sym == "NIFTY" else "NIFTY BANK"
            for item in r.json().get("data", []):
                if item.get("index") == target:
                    return float(item.get("last"))
    except Exception:
        pass
    return None


def get_strike_for_mode(spot, step, strike_input, strike_mode, opt_type):
    if strike_input and int(strike_input) > 0:
        return int(strike_input)
    atm = round(spot / step) * step
    if strike_mode == "1-Step ITM":
        return atm - step if opt_type == "CE" else atm + step
    return atm


def fetch_dhan_auto_market(token, client_id, index_name, strike_input, strike_mode):
    cfg = INDEX_CONFIG[index_name]
    spot = cfg["default_spot"]
    step = cfg["step"]

    pcr = 1.05
    ce_strike = get_strike_for_mode(spot, step, strike_input, strike_mode, "CE")
    pe_strike = get_strike_for_mode(spot, step, strike_input, strike_mode, "PE")
    ce_ltp = cfg["base_ltp"]
    pe_ltp = round(cfg["base_ltp"] * 0.96, 2)
    ce_delta, pe_delta = 0.54, -0.52
    ce_theta, pe_theta = round(-cfg["base_ltp"] * 0.16, 1), round(-cfg["base_ltp"] * 0.15, 1)
    expiry = (datetime.now() + timedelta(days=(3 - datetime.now().weekday()) % 7)).strftime("%Y-%m-%d")
    source_mode = "DEMO FALLBACK"
    debug_msg = ""
    trend_info = {"trend": "UNKNOWN", "ema9": None, "ema21": None, "vwap": None}

    cid = (client_id or DEFAULT_CLIENT_ID).strip()
    active_token = (token or DEFAULT_DHAN_TOKEN).strip()

    if active_token and len(active_token) > 15:
        headers = {
            "access-token": active_token,
            "client-id": cid,
            "Content-Type": "application/json",
            "Accept": "application/json"
        }

        try:
            ltp_url = "https://api.dhan.co/v2/marketfeed/ltp"
            r = requests.post(ltp_url, headers=headers, json={cfg["seg"]: [cfg["sec_id"]]}, timeout=5)
            if r.status_code == 200:
                res_json = r.json()
                data = res_json.get("data", {}).get(cfg["seg"], {})
                fetched_spot = data.get(str(cfg["sec_id"]), {}).get("last_price")
                if fetched_spot:
                    spot = float(fetched_spot)
                    source_mode = "DHAN LIVE"
                else:
                    debug_msg = f"Dhan LTP Empty: {res_json.get('remarks', 'Check Data API')}"
            else:
                debug_msg = f"Dhan API {r.status_code}: {r.text[:80]}"

            exp_url = "https://api.dhan.co/v2/optionchain/expirylist"
            r_exp = requests.post(exp_url, headers=headers, json={"UnderlyingScrip": cfg["sec_id"], "UnderlyingSeg": cfg["seg"]}, timeout=5)
            if r_exp.status_code == 200:
                exp_list = r_exp.json().get("data", [])
                if exp_list:
                    expiry = exp_list[0]

            oc_url = "https://api.dhan.co/v2/optionchain"
            r_oc = requests.post(oc_url, headers=headers, json={"UnderlyingScrip": cfg["sec_id"], "UnderlyingSeg": cfg["seg"], "Expiry": expiry}, timeout=6)
            if r_oc.status_code == 200:
                oc_data = r_oc.json().get("data", {})
                if oc_data.get("last_price"):
                    spot = float(oc_data["last_price"])
                ce_strike = get_strike_for_mode(spot, step, strike_input, strike_mode, "CE")
                pe_strike = get_strike_for_mode(spot, step, strike_input, strike_mode, "PE")

                oc_map = oc_data.get("oc", {})
                if oc_map:
                    total_ce_oi, total_pe_oi = 0, 0
                    for k, v in oc_map.items():
                        total_ce_oi += v.get("ce", {}).get("oi", 0)
                        total_pe_oi += v.get("pe", {}).get("oi", 0)
                    if total_ce_oi > 0:
                        pcr = round(total_pe_oi / total_ce_oi, 2)

                    ce_key = f"{ce_strike:.6f}"
                    pe_key = f"{pe_strike:.6f}"
                    ce_leg = oc_map.get(ce_key, {}).get("ce", {})
                    pe_leg = oc_map.get(pe_key, {}).get("pe", {})
                    if ce_leg.get("last_price"):
                        ce_ltp = float(ce_leg["last_price"])
                        ce_delta = round(float(ce_leg.get("greeks", {}).get("delta", ce_delta)), 2)
                        ce_theta = round(float(ce_leg.get("greeks", {}).get("theta", ce_theta)), 1)
                    if pe_leg.get("last_price"):
                        pe_ltp = float(pe_leg["last_price"])
                        pe_delta = round(float(pe_leg.get("greeks", {}).get("delta", pe_delta)), 2)
                        pe_theta = round(float(pe_leg.get("greeks", {}).get("theta", pe_theta)), 1)
                    source_mode = "DHAN LIVE"
                    debug_msg = ""

            # Fetch 5-min EMA 9/21 + VWAP Trend
            trend_info = fetch_spot_trend_ema_vwap(active_token, cid, cfg)

        except Exception as e:
            debug_msg = f"Conn Err: {str(e)[:60]}"
    else:
        debug_msg = "Dhan Token रिकामा किंवा
