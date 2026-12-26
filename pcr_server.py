import os
import time
import json
import requests
from http.server import HTTPServer, SimpleHTTPRequestHandler
import threading
from collections import deque

pcr_history = deque(maxlen=60)
last_alert_zone = None

latest_data = {
    "status": "Loading...",
    "expiry": "",
    "spot": 0,
    "oi_pcr": 0,
    "chg_oi_pcr": 0,
    "total_pe_oi": 0,
    "total_ce_oi": 0,
    "max_pain": 0,
    "max_ce_strike": 0,
    "max_ce_oi": 0,
    "max_pe_strike": 0,
    "max_pe_oi": 0,
    "sentiment": "Waiting for NSE...",
    "updated": "--:--:--",
    "history": []
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nseindia.com/option-chain"
}

def send_telegram_alert(message):
    token = os.environ.get("TELEGRAM_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Telegram alert skipped: TELEGRAM_TOKEN or TELEGRAM_CHAT_ID not set.")
        return
    try:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        resp = requests.post(
            url,
            json={"chat_id": chat_id, "text": message},
            timeout=10
        )
        if resp.status_code != 200:
            print(f"Telegram API error {resp.status_code}: {resp.text}")
    except Exception as e:
        print("Telegram alert error:", e)

def calculate_max_pain(strikes_oi):
    strikes = sorted(strikes_oi.keys())
    if not strikes:
        return 0
    min_pain = float("inf")
    max_pain_strike = 0
    for test_price in strikes:
        total_pain = 0
        for s, (ce_oi, pe_oi) in strikes_oi.items():
            if test_price > s:
                total_pain += (test_price - s) * ce_oi
            elif test_price < s:
                total_pain += (s - test_price) * pe_oi
        if total_pain < min_pain:
            min_pain = total_pain
            max_pain_strike = test_price
    return max_pain_strike

def fetch_nse_pcr():
    global latest_data, last_alert_zone
    session = requests.Session()
    session.headers.update(HEADERS)

    while True:
        try:
            session.get("https://www.nseindia.com/option-chain", timeout=15)
            time.sleep(1.5)

            info_url = "https://www.nseindia.com/api/option-chain-contract-info?symbol=NIFTY"
            info_resp = session.get(info_url, timeout=15)
            if info_resp.status_code != 200:
                raise Exception(f"Contract info HTTP {info_resp.status_code}")

            expiry_dates = info_resp.json().get("expiryDates", [])
            current_expiry = expiry_dates[0] if expiry_dates else ""

            url = f"https://www.nseindia.com/api/option-chain-v3?type=Indices&symbol=NIFTY&expiry={current_expiry}"
            resp = session.get(url, timeout=15)
            if resp.status_code != 200:
                raise Exception(f"Option chain HTTP {resp.status_code}")

            data = resp.json()
            records = data.get("records", {})
            spot = records.get("underlyingValue", 0)

            total_ce_oi = 0
            total_pe_oi = 0
            chg_ce_oi = 0
            chg_pe_oi = 0

            max_ce_strike = 0
            max_ce_oi = 0
            max_pe_strike = 0
            max_pe_oi = 0
            strikes_oi = {}

            for item in records.get("data", []):
                strike = item.get("strikePrice", 0)
                ce_oi = 0
                pe_oi = 0

                if "CE" in item:
                    ce_oi = item["CE"].get("openInterest", 0)
                    total_ce_oi += ce_oi
                    chg_ce_oi += item["CE"].get("changeinOpenInterest", 0)
                    if ce_oi > max_ce_oi:
                        max_ce_oi = ce_oi
                        max_ce_strike = strike

                if "PE" in item:
                    pe_oi = item["PE"].get("openInterest", 0)
                    total_pe_oi += pe_oi
                    chg_pe_oi += item["PE"].get("changeinOpenInterest", 0)
                    if pe_oi > max_pe_oi:
                        max_pe_oi = pe_oi
                        max_pe_strike = strike

                if strike:
                    strikes_oi[strike] = (ce_oi, pe_oi)

            oi_pcr = round(total_pe_oi / total_ce_oi, 3) if total_ce_oi > 0 else 0
            chg_oi_pcr = round(chg_pe_oi / chg_ce_oi, 3) if chg_ce_oi != 0 else 0
            max_pain = calculate_max_pain(strikes_oi)
            now_str = time.strftime("%I:%M %p")

            if oi_pcr > 0:
                pcr_history.append({"t": now_str, "v": oi_pcr})

            if oi_pcr >= 1.25:
                sentiment = "STRONG BULLISH (Put Writing)"
                zone = "STRONG_BULLISH"
            elif oi_pcr >= 1.0:
                sentiment = "MILD BULLISH (Support Active)"
                zone = "BULLISH"
            elif oi_pcr >= 0.75:
                sentiment = "SIDEWAYS / NEUTRAL"
                zone = "NEUTRAL"
            else:
                sentiment = "BEARISH (Call Resistance)"
                zone = "BEARISH"

            latest_data = {
                "status": "LIVE",
                "expiry": current_expiry,
                "spot": spot,
                "oi_pcr": oi_pcr,
                "chg_oi_pcr": chg_oi_pcr,
                "total_pe_oi": total_pe_oi,
                "total_ce_oi": total_ce_oi,
                "max_pain": max_pain,
                "max_ce_strike": max_ce_strike,
                "max_ce_oi": max_ce_oi,
                "max_pe_strike": max_pe_strike,
                "max_pe_oi": max_pe_oi,
                "sentiment": sentiment,
                "updated": time.strftime("%I:%M:%S %p"),
                "history": list(pcr_history)
            }
            print(f"[{latest_data['updated']}] Nifty: {spot} | PCR: {oi_pcr} | MP: {max_pain}")

            if last_alert_zone is None:
                send_telegram_alert(
                    f"Nifty 50 PCR App Updated & Live\n"
                    f"PCR: {oi_pcr} ({sentiment})\n"
                    f"Spot: {spot} | Max Pain: {max_pain}\n"
                    f"Updated: {latest_data['updated']}"
                )
            elif zone != last_alert_zone:
                send_telegram_alert(
                    f"PCR Zone Shift Alert!\n"
                    f"New Zone: {sentiment}\n"
                    f"PCR: {oi_pcr}\n"
                    f"Spot: {spot} | Max Pain: {max_pain}\n"
                    f"Time: {latest_data['updated']}"
                )
            last_alert_zone = zone

        except Exception as e:
            latest_data["status"] = "RETRYING..."
            print("Fetch error (retrying in 30s):", e)
            time.sleep(30)
            continue

        time.sleep(60)

class WidgetHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/data":
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(json.dumps(latest_data).encode())
            except (BrokenPipeError, ConnectionResetError):
                pass
        else:
            try:
                super().do_GET()
            except (BrokenPipeError, ConnectionResetError):
                pass

    def log_message(self, format, *args):
        pass

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8765))
    send_telegram_alert("Nifty 50 PCR Server restarted on Render. Fetching live data...")
    threading.Thread(target=fetch_nse_pcr, daemon=True).start()
    print(f"Nifty 50 PCR running on port {port}")
    HTTPServer(("0.0.0.0", port), WidgetHandler).serve_forever()
