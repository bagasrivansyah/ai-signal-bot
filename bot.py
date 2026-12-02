import os
import requests
import telebot
import json
import time
import threading
import re
from datetime import datetime, timezone, timedelta
from flask import Flask, render_template_string
from telebot.types import ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton
from groq import Groq
from dotenv import load_dotenv

load_dotenv()

# === CONFIGURATION ===
TOKEN_TELEGRAM = os.getenv("TOKEN_TELEGRAM")
CHAT_ID = os.getenv("CHAT_ID") or os.getenv("ID_CHAT_TELEGRAM")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
PORT = int(os.getenv("PORT", "8080"))
STATE_FILE = os.getenv("STATE_FILE", "state.json")
try:
    LEVERAGE = int(str(os.getenv("LEVERAGE", "20")).strip().rstrip("xX"))
except ValueError:
    LEVERAGE = 20

# --- KEAMANAN: WHITELIST SYSTEM (OS VAR) ---
RAW_WHITELIST = os.getenv("WHITELIST_IDS", "")
WHITELIST_IDS = [int(i.strip()) for i in RAW_WHITELIST.split(",") if i.strip().isdigit()]

ACTIVE_SIGNALS = []
TRADE_HISTORY = []
COOLDOWN_COINS = {}

STABLE_COINS = ["USDCUSDT", "FDUSDUSDT", "TUSDUSDT", "DAIUSDT", "AEURUSDT", "EURUSDT", "GBPUSDT", "BUSDUSDT", "USDPUSDT", "USD1USDT", "USDTUSDT", "UUSDT", "RLUSDUSDT"]
GROQ_MODEL = "openai/gpt-oss-120b"

# --- STATE PERSISTENCE (sinyal aktif, riwayat, cooldown) ---
# Sebelumnya semua state hanya di memori: sekali proses restart (redeploy
# Railway), sinyal yang sedang dimonitor, riwayat trade (bahan belajar
# win-rate), dan cooldown 4 jam semuanya hilang. State disimpan ke file
# JSON setiap kali berubah dan dimuat saat startup. Catatan: file ini hidup
# di filesystem container — selamat dari restart proses, tapi TIDAK selamat
# dari redeploy yang ganti container; untuk itu perlu database.
def save_state():
    try:
        with open(STATE_FILE, "w") as f:
            json.dump({
                "signals": ACTIVE_SIGNALS,
                "history": TRADE_HISTORY[-200:],
                "cooldown": {k: v.isoformat() for k, v in COOLDOWN_COINS.items()},
            }, f)
    except Exception:
        pass

def load_state():
    global ACTIVE_SIGNALS, TRADE_HISTORY, COOLDOWN_COINS
    try:
        with open(STATE_FILE) as f:
            data = json.load(f)
        ACTIVE_SIGNALS = data.get("signals", [])
        TRADE_HISTORY = data.get("history", [])
        COOLDOWN_COINS = {
            k: datetime.fromisoformat(v)
            for k, v in data.get("cooldown", {}).items()
        }
    except Exception:
        pass

bot = telebot.TeleBot(TOKEN_TELEGRAM, threaded=True, num_threads=15)
client_groq = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None
app = Flask(__name__)

# --- DASHBOARD HTML (ULTRA-LUXURY WITH LIVE HIT TRACKER & DUAL ALERTS) ---
HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
    <title>NEXUS QUANTUM</title>
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Orbitron:wght@400;700&family=JetBrains+Mono&display=swap');
        
        body { 
            background-color: #000; 
            color: #00ff88; 
            font-family: 'JetBrains Mono', monospace; 
            margin: 0; padding: 0;
            overflow-x: hidden;
            background-image: radial-gradient(circle at 50% 50%, #0a2a1a 0%, #000 100%);
        }

        /* Scanline Effect */
        body::before {
            content: " ";
            display: block;
            position: fixed;
            top: 0; left: 0; bottom: 0; right: 0;
            background: linear-gradient(rgba(18, 16, 16, 0) 50%, rgba(0, 0, 0, 0.25) 50%), linear-gradient(90deg, rgba(255, 0, 0, 0.06), rgba(0, 255, 0, 0.02), rgba(0, 0, 255, 0.06));
            z-index: 9999;
            width: 100%; height: 100%;
            background-size: 100% 2px, 3px 100%;
            pointer-events: none;
        }

        .app-container { padding: 20px; max-width: 500px; margin: auto; }

        .app-header {
            text-align: center;
            padding: 20px 0;
            border-bottom: 1px solid #00ff88;
            margin-bottom: 25px;
        }

        .app-header h1 {
            font-family: 'Orbitron', sans-serif;
            font-size: 20px;
            margin: 0;
            letter-spacing: 5px;
            text-shadow: 0 0 10px #00ff88;
        }

        .status-bar {
            font-size: 10px;
            color: #888;
            margin-top: 5px;
            display: flex;
            justify-content: center;
            gap: 15px;
        }

        .pulse {
            width: 8px; height: 8px;
            background: #00ff88;
            border-radius: 50%;
            display: inline-block;
            animation: pulse-animation 2s infinite;
        }

        @keyframes pulse-animation {
            0% { box-shadow: 0 0 0 0px rgba(0, 255, 136, 0.7); }
            100% { box-shadow: 0 0 0 10px rgba(0, 255, 136, 0); }
        }

        .signal-card {
            background: rgba(10, 10, 10, 0.8);
            border: 1px solid #333;
            margin-bottom: 20px;
            position: relative;
            padding: 15px;
            overflow: hidden;
            cursor: pointer;
        }

        .signal-card::after {
            content: "";
            position: absolute;
            top: 0; left: 0;
            width: 4px; height: 100%;
            background: #00ff88;
        }

        .signal-card.short::after { background: #ff4444; }
        .signal-card.short { border-color: rgba(255, 68, 68, 0.3); }

        .card-header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 15px;
        }

        .symbol { font-family: 'Orbitron', sans-serif; font-size: 18px; color: #fff; }
        .badge {
            font-size: 10px;
            padding: 2px 8px;
            background: #00ff88;
            color: #000;
            font-weight: bold;
        }
        .badge.short { background: #ff4444; }

        .entry-price {
            font-size: 24px;
            text-align: center;
            color: #00ccff;
            margin: 10px 0;
            border: 1px dashed #333;
            padding: 10px;
        }

        .target-grid {
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 10px;
            margin-top: 15px;
        }

        .target-box {
            font-size: 10px;
            text-align: center;
            border: 1px solid #222;
            padding: 5px;
            transition: 0.5s;
        }

        /* --- STYLES FOR HIT TRACKER --- */
        .target-hit {
            border-color: #ffcc00 !important;
            color: #ffcc00 !important;
            background: rgba(255, 204, 0, 0.15);
            box-shadow: inset 0 0 10px #ffcc00;
            font-weight: bold;
        }

        .target-box span { display: block; color: #fff; font-size: 12px; margin-top: 3px; }
        .target-hit span { color: #ffcc00 !important; }

        .sl-box {
            margin-top: 15px;
            padding: 8px;
            background: rgba(255, 68, 68, 0.1);
            border: 1px solid #441111;
            color: #ff4444;
            text-align: center;
            font-size: 12px;
        }

        .prob-bar-container { margin-top: 15px; }
        .prob-text { font-size: 9px; color: #555; display: flex; justify-content: space-between; }
        .prob-bg { width: 100%; height: 3px; background: #111; margin-top: 5px; }
        .prob-fill { height: 100%; background: #00ff88; box-shadow: 0 0 5px #00ff88; }

        .no-signal {
            text-align: center;
            margin-top: 100px;
            color: #333;
            font-size: 14px;
        }

        /* --- STYLES FOR MODAL & ALERTS --- */
        #alert-init-btn { width: 100%; padding: 12px; background: #00ff88; color: #00; border: none; font-family: 'Orbitron'; font-weight: bold; cursor: pointer; margin-bottom: 20px; box-shadow: 0 0 15px #00ff88; }
        
        #modal { display: none; position: fixed; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0,0,0,0.98); z-index: 10000; overflow-y: auto; }
        .modal-body { padding: 20px; max-width: 500px; margin: auto; }
        .close-modal { color: #ff4444; text-align: right; margin-bottom: 15px; cursor: pointer; font-size: 14px; font-family: 'Orbitron'; }
        #chart-div { width: 100%; height: 320px; border: 1px solid #333; margin-bottom: 20px; }
        .reason-title { color: #00ff88; font-size: 14px; margin-bottom: 10px; border-bottom: 1px solid #222; padding-bottom: 5px; font-family: 'Orbitron'; }
        .reason-content { color: #ccc; font-size: 13px; line-height: 1.6; }
    </style>
    <script type="text/javascript" src="https://s3.tradingview.com/tv.js"></script>
</head>
<body>
    <div class="app-container">
        <button id="alert-init-btn" onclick="initSystem()">[ INITIALIZE NEURAL INTERFACE ]</button>

        <div class="app-header">
            <h1>NEXUS QUANTUM</h1>
            <div class="status-bar">
                <h1>BAGAS RIVANSYAH</h1>
                <span><div class="pulse"></div> LIVE_CORE</span>
                <span>ISO_LEVERAGE: 20X</span>
                <span>v5.0.2</span>
            </div>
        </div>

        {% if signals %}
            {% for s in signals %}
            <div class="signal-card {{ 'short' if s.signal == 'SHORT' else '' }}" 
                 onclick="openModal('{{ s.symbol }}', '{{ s.reason }}')">
                <div class="card-header">
                    <div class="symbol">#{{ s.symbol }}</div>
                    <div class="badge {{ 'short' if s.signal == 'SHORT' else '' }}">{{ s.signal }} VECTOR</div>
                </div>
                <div class="entry-price">{{ s.entry }}</div>
                <div class="target-grid">
                    <div class="target-box {{ 'target-hit' if s.tp1_n else '' }}">TARGET 1<span>{{ s.tp1 }}</span></div>
                    <div class="target-box {{ 'target-hit' if s.tp2_n else '' }}">TARGET 2<span>{{ s.tp2 }}</span></div>
                    <div class="target-box {{ 'target-hit' if s.tp3_n else '' }}">TARGET 3<span>{{ s.tp3 }}</span></div>
                </div>
                <div class="sl-box">STOP LOSS: {{ s.sl }}</div>
                <div class="prob-bar-container">
                    <div class="prob-text">
                        <span>NEURAL_CONFIDENCE</span>
                        <span>{{ s.probability }}%</span>
                    </div>
                    <div class="prob-bg"><div class="prob-fill" style="width: {{ s.probability }}%"></div></div>
                </div>
            </div>
            {% endfor %}
        {% else %}
            <div class="no-signal">
                [ SEARCHING FOR DEEP LIQUIDITY ]<br>
                <span style="font-size: 10px; color: #111;">SCANNING_ALL_PAIRS_BINANCE_FUTURES</span>
            </div>
        {% endif %}
    </div>

    <div id="modal">
        <div class="modal-body">
            <div class="close-modal" onclick="closeModal()">[ CLOSE_TERMINAL X ]</div>
            <div id="chart-div"></div>
            <div class="reason-title">💡 NEURAL REASONING REPORT:</div>
            <div id="reason-content" class="reason-content"></div>
        </div>
    </div>

    <audio id="newSigBeep" src="https://assets.mixkit.co/active_storage/sfx/2568/2568-preview.mp3"></audio>
    <audio id="hitChime" src="https://assets.mixkit.co/active_storage/sfx/1435/1435-preview.mp3"></audio>

    <script>
        // Data monitoring untuk perbandingan JS
        const currentData = [
            {% for s in signals %}
            { symbol: "{{ s.symbol }}", tp1: {{ 'true' if s.tp1_n else 'false' }}, tp2: {{ 'true' if s.tp2_n else 'false' }} },
            {% endfor %}
        ];

        function initSystem() {
            Notification.requestPermission();
            // Unlock audio on mobile devices
            document.getElementById('newSigBeep').play().then(() => document.getElementById('newSigBeep').pause());
            document.getElementById('hitChime').play().then(() => document.getElementById('hitChime').pause());
            document.getElementById('alert-init-btn').style.display = 'none';
        }

        function checkPerformance() {
            let lastCache = JSON.parse(localStorage.getItem('nexus_brain') || "[]");
            let playHit = false;
            let playNew = false;

            currentData.forEach(curr => {
                let old = lastCache.find(o => o.symbol === curr.symbol);
                if (!old) {
                    playNew = true; // Koin baru muncul di daftar
                } else {
                    if (curr.tp1 && !old.tp1) playHit = true; // Status TP1 berubah jadi HIT
                    if (curr.tp2 && !old.tp2) playHit = true; // Status TP2 berubah jadi HIT
                }
            });

            if (playHit) {
                document.getElementById('hitChime').play();
            } else if (playNew && lastCache.length > 0) {
                document.getElementById('newSigBeep').play();
                if (Notification.permission === "granted") {
                    new Notification("NEXUS QUANTUM", { body: "New Institutional Signal Identified!" });
                }
            }
            localStorage.setItem('nexus_brain', JSON.stringify(currentData));
        }

        function openModal(symbol, reason) {
            document.getElementById('modal').style.display = 'block';
            document.getElementById('reason-content').innerText = reason;
            new TradingView.widget({
                "width": "100%", "height": 320, "symbol": "BINANCE:" + symbol,
                "interval": "60", "timezone": "Etc/UTC", "theme": "dark", "style": "1",
                "locale": "en", "enable_publishing": false, "hide_top_toolbar": true,
                "container_id": "chart-div"
            });
        }

        function closeModal() {
            document.getElementById('modal').style.display = 'none';
            document.getElementById('chart-div').innerHTML = "";
        }

        checkPerformance();
        
        setInterval(() => {
            if (document.getElementById('modal').style.display !== 'block') {
                location.reload();
            }
        }, 25000);
    </script>
</body>
</html>
"""

@app.route('/')
def dashboard():
    return render_template_string(HTML_TEMPLATE, signals=ACTIVE_SIGNALS)

# --- SCANNER TRADINGVIEW ---
def get_tradingview_data(symbol):
    try:
        url = "https://scanner.tradingview.com/crypto/scan"
        payload = {
            "symbols": {
                "tickers": [f"BINANCE:{symbol}"],
                "query": {"types": []}
            },
            "columns": [
                "close","RSI","ADX",
                "EMA50","EMA200",
                "Stoch.K","Stoch.D",
                "AO","Mom","ROC"
            ]
        }
        res = requests.post(url, json=payload, timeout=10)
        data = res.json()
        if not data.get("data"):
            return None
        d = data["data"][0]["d"]
        return {
            "price": d[0],
            "rsi": d[1],
            "adx": d[2],
            "ema50": d[3],
            "ema200": d[4],
            "stoch_k": d[5],
            "stoch_d": d[6],
            "ao": d[7],
            "mom": d[8],
            "roc": d[9]
        }
    except:
        return None

# --- FUNGSI PROTEKSI ---
def is_authorized(uid):
    if not WHITELIST_IDS: return True
    return uid in WHITELIST_IDS

def denied_access(message):
    msg = (
        f"╔══════════════════════╗\n"
        f"    **SYSTEM ACCESS DENIED**\n"
        f"╚══════════════════════╝\n\n"
        f"🔴 **CRITICAL:** ID `{message.from_user.id}` is unregistered.\n"
        f"⚠️ This terminal is encrypted for VIP members only."
    )
    bot.reply_to(message, msg, parse_mode="Markdown")

def calculate_roi(entry, target, side):
    try:
        entry, target = float(entry), float(target)
        if entry == 0: return 0
        diff = (target - entry) if str(side).upper() == "LONG" else (entry - target)
        return (diff / entry) * 100 * LEVERAGE
    except: return 0

def format_price(val):
    try:
        if val is None or float(val) == 0: return "0"
        val = float(val)
        if val < 0.0001: return f"{val:.10f}".rstrip('0').rstrip('.')
        if val < 1: return f"{val:.6f}".rstrip('0').rstrip('.')
        return f"{val:,.2f}"
    except: return str(val)

# === PRICE SOURCE: BINANCE DENGAN FALLBACK BINGX ===
# Binance Futures (fapi.binance.com) menjawab HTTP 451 "restricted location"
# di jaringan ini dan kemungkinan besar juga di region default Railway (US).
# Tanpa fallback, bot ini MATI TOTAL di sana: scanner pulang kosong,
# semua analisis jadi SKIP, monitor tidak bisa ambil harga, /cek selalu
# "IDENTIFIER_NOT_FOUND". Semua fungsi di bawah mencoba Binance dulu,
# lalu BingX, dan mengembalikan bentuk data yang SAMA supaya pemanggil
# tidak perlu tahu sumbernya.
def call_binance_api(endpoint):
    url = f"https://fapi.binance.com{endpoint}"
    try:
        response = requests.get(url, timeout=10)
        if response.status_code == 200: return response.json()
    except: return None
    return None

def call_bingx_api(endpoint):
    url = f"https://open-api.bingx.com{endpoint}"
    try:
        response = requests.get(url, timeout=10)
        if response.status_code == 200:
            data = response.json()
            if isinstance(data, dict) and data.get("code") == 0:
                return data.get("data")
    except: return None
    return None

def _to_bingx_symbol(symbol):
    # BTCUSDT -> BTC-USDT
    if symbol.endswith("USDT"):
        return symbol[:-4] + "-USDT"
    return symbol

def _to_binance_symbol(symbol):
    return symbol.replace("-", "")

def get_ticker_24hr_list():
    """Semua ticker 24h sebagai list dict {symbol, lastPrice,
    priceChangePercent, quoteVolume} dalam format Binance (BTCUSDT)."""
    res = call_binance_api("/fapi/v1/ticker/24hr")
    if isinstance(res, list) and res:
        return res
    data = call_bingx_api("/openApi/swap/v2/quote/ticker")
    if isinstance(data, list) and data:
        return [{
            "symbol": _to_binance_symbol(t.get("symbol", "")),
            "lastPrice": t.get("lastPrice"),
            "priceChangePercent": t.get("priceChangePercent"),
            "quoteVolume": t.get("quoteVolume"),
        } for t in data]
    return None

def get_ticker_24hr(symbol):
    """Satu ticker 24h: {symbol, lastPrice, priceChangePercent, quoteVolume}."""
    res = call_binance_api(f"/fapi/v1/ticker/24hr?symbol={symbol}")
    if isinstance(res, dict) and res.get("lastPrice") is not None:
        return res
    data = call_bingx_api(f"/openApi/swap/v2/quote/ticker?symbol={_to_bingx_symbol(symbol)}")
    if isinstance(data, dict) and data.get("lastPrice") is not None:
        return {
            "symbol": symbol,
            "lastPrice": data.get("lastPrice"),
            "priceChangePercent": data.get("priceChangePercent"),
            "quoteVolume": data.get("quoteVolume"),
        }
    return None

def get_klines(symbol, interval, limit):
    """Klines sebagai list [openTime, open, high, low, close, ...] kronologis.
    BingX mengembalikan NEWEST-FIRST, jadi dibalik + candle yang masih
    terbentuk dibuang; Binance dipakai apa adanya (perilaku lama)."""
    res = call_binance_api(f"/fapi/v1/klines?symbol={symbol}&interval={interval}&limit={limit}")
    if isinstance(res, list) and res:
        return res
    data = call_bingx_api(
        f"/openApi/swap/v3/quote/klines?symbol={_to_bingx_symbol(symbol)}&interval={interval}&limit={limit}")
    if isinstance(data, list) and data:
        rows = [{
            "t": int(k.get("time", 0)),
            "o": k.get("open"), "h": k.get("high"),
            "l": k.get("low"), "c": k.get("close"),
        } for k in data]
        rows.sort(key=lambda r: r["t"])
        rows = rows[:-1]  # buang candle yang masih terbentuk
        return [[r["t"], r["o"], r["h"], r["l"], r["c"], "0"] for r in rows]
    return None

def get_price(symbol):
    """Harga terakhir: {"price": float} atau None."""
    res = call_binance_api(f"/fapi/v1/ticker/price?symbol={symbol}")
    if isinstance(res, dict) and res.get("price") is not None:
        return {"price": res["price"]}
    data = call_bingx_api(f"/openApi/swap/v2/quote/ticker?symbol={_to_bingx_symbol(symbol)}")
    if isinstance(data, dict) and data.get("lastPrice") is not None:
        return {"price": data["lastPrice"]}
    return None

def get_multi_tf_technical(symbol, tv_data=None):
    try:
        if tv_data is None:
            tv_data = get_tradingview_data(symbol)
        if not tv_data:
            return "SKIP"
        # Klines lewat layer harga (Binance, fallback BingX)
        data_4h = get_klines(symbol, "4h", 15)
        data_1h = get_klines(symbol, "1h", 30)
        if not data_4h or len(data_4h) < 6 or not data_1h or len(data_1h) < 2:
            return "INSUFFICIENT"
        c4h = [{"c": float(x[4])} for x in data_4h]
        trend_4h = "BULLISH" if c4h[-1]['c'] > c4h[-5]['c'] else "BEARISH"
        c1h = [{"c": float(x[4]), "h": float(x[2]), "l": float(x[3])} for x in data_1h]
        return {
            "trend_4h": trend_4h,
            "price_1h": c1h[-1]['c'],
            "high_24h": max([x['h'] for x in c1h]),
            "low_24h": min([x['l'] for x in c1h])
        }
    except: return None

# --- VALIDASI SINYAL SEBELUM DIKIRIM ---
# Sebelumnya bot mengirim mentah-mentah apa pun yang dikembalikan Groq:
# tanpa entry/SL/TP lengkap, tanpa cek risk:reward, tanpa cek apakah entry
# sudah kelewat harga pasar. Gerbang ini menolak sinyal yang melanggar
# aturan risiko sebelum sampai ke channel.
def validate_signal(sig, current_price=None, defensive=False):
    """Return (ok, alasan). Aturan: entry+SL+TP1 wajib ada, probabilitas
    81-99, R:R ke TP1 >= 1.5 (2.0 saat DEFENSIVE), level berurutan dengan
    benar, entry berupa level limit yang belum kelewat dan <= 5% dari harga
    pasar saat ini."""
    if not sig or sig == "SKIP":
        return False, "empty"
    side = str(sig.get("signal", "")).upper()
    if side not in ("LONG", "SHORT"):
        return False, "not LONG/SHORT"
    try:
        entry = float(sig.get("entry") or 0)
        tp1 = float(sig.get("tp1") or 0)
        tp2 = float(sig.get("tp2") or 0)
        tp3 = float(sig.get("tp3") or 0)
        sl = float(sig.get("sl") or 0)
        prob = int(float(sig.get("probability") or 0))
    except (TypeError, ValueError):
        return False, "bad numbers"
    if not entry or not tp1 or not sl:
        return False, "missing entry/tp1/sl"
    if not (81 <= prob <= 99):
        return False, "probability out of 81-99"
    risk = abs(entry - sl)
    reward = abs(tp1 - entry)
    min_rr = 2.0 if defensive else 1.5
    if risk <= 0 or reward / risk < min_rr:
        return False, f"R:R to TP1 < {min_rr}"
    if defensive and prob < 88:
        return False, "DEFENSIVE needs probability >= 88"
    if side == "LONG" and not (sl < entry < tp1):
        return False, "levels out of order (LONG)"
    if side == "SHORT" and not (tp1 < entry < sl):
        return False, "levels out of order (SHORT)"
    if tp2 and ((side == "LONG" and tp2 <= tp1) or (side == "SHORT" and tp2 >= tp1)):
        return False, "TP2 not beyond TP1"
    if tp3 and ((side == "LONG" and tp3 <= tp2) or (side == "SHORT" and tp3 >= tp2)):
        return False, "TP3 not beyond TP2"
    if current_price:
        current_price = float(current_price)
        # Entry limit LONG duduk DI BAWAH harga pasar dan SHORT DI ATASnya.
        # Level sudah kelewat bila harga sudah bergerak MELALUI entry:
        # LONG kelewat = harga sudah jatuh di bawah entry; SHORT kelewat =
        # harga sudah naik di atas entry (toleransi 0,5%).
        if side == "LONG" and current_price < entry * 0.995:
            return False, "LONG entry already passed"
        if side == "SHORT" and current_price > entry * 1.005:
            return False, "SHORT entry already passed"
        if abs(entry - current_price) / current_price > 0.05:
            return False, "entry >5% from market"
    return True, "ok"

def get_ai_analysis(coin_data):
    if not client_groq: return None
    
    symbol = coin_data.get('symbol')
    price = float(coin_data.get('lastPrice') or coin_data.get('price', 0))

    tv_data = get_tradingview_data(symbol)
    if not tv_data:
        return "SKIP"

    tf_data = get_multi_tf_technical(symbol, tv_data)
    if tf_data == "INSUFFICIENT" or tf_data is None:
        return "SKIP"

    learning_log = ""
    if TRADE_HISTORY:
        recent = TRADE_HISTORY[-50:]
        learning_log = "\n[PAST PERFORMANCE CONTEXT]:\n" + "\n".join([f"- {r['symbol']}: {r['status']} ({r['roi']:+.1f}%)" for r in recent])
        wins = [t for t in TRADE_HISTORY if t['roi'] > 0]
        win_rate = (len(wins) / len(TRADE_HISTORY)) * 100 if TRADE_HISTORY else 0
        bias = "BULLISH" if win_rate > 55 else "DEFENSIVE"
    else:
        win_rate = 0
        bias = "NEUTRAL"

    prompt = f"""
    Role: Lead Quantitative Researcher at Hedge Fund.
    System Status: Analyze {symbol} at {format_price(price)}.
    Matrix: 4H Trend {tf_data['trend_4h']}, 1H Price Action.
    {learning_log}

    [QUANT LEARNING METRICS]
    - Win Rate: {win_rate:.1f}% | Bias: {bias}

    Task: Berikan Sniper Signal berbasis Machine Learning SMC & Quantitative Model.
    Logic Protocols:
    1. Dynamic Confidence: Hitung skor probabilitas unik (Range 81% - 99%).
    2. Architecture: AMD Logic. Cari area Discount.
    3. Exit Strategy: Fibonacci 1.618.
    4. NO Scientific Notation.
    5. ENTRY ADALAH HARGA LIMIT DI LEVEL, BUKAN HARGA PASAR: LONG masuk di
       dekat support/discount zone (di bawah harga sekarang), SHORT masuk di
       dekat resistance/premium zone (di atas harga sekarang), maksimal 5%
       dari harga sekarang. Jangan pernah mengisi entry = harga sekarang.
    6. Reward:risk ke TP1 minimal 1.5. Bila Bias DEFENSIVE, hanya kirim
       LONG/SHORT bila probability >= 88 dan reward:risk ke TP1 >= 2.0;
       bila tidak memenuhi, kembalikan WAIT.
    7. Bila bukti saling bertentangan atau tidak ada level yang bersih,
       kembalikan WAIT — jangan memaksakan sinyal.
    
[REAL-TIME TECHNICAL DATA - TRADINGVIEW]
- RSI: {tv_data['rsi']}
- ADX: {tv_data['adx']}
- EMA50: {tv_data['ema50']}
- EMA200: {tv_data['ema200']}
- Stochastic: K={tv_data['stoch_k']} D={tv_data['stoch_d']}
- Momentum: {tv_data['mom']}
- ROC: {tv_data['roc']}
- 24h Range: low {tf_data['low_24h']} / high {tf_data['high_24h']}

    Output JSON ONLY:
    {{
        "symbol": "{symbol}", "signal": "LONG/SHORT/WAIT", "entry": 0,
        "tp1": 0, "tp2": 0, "tp3": 0, "sl": 0, "probability": 0,
        "reason": "Expert SMC terminology."
    }}
    """
    try:
        completion = client_groq.chat.completions.create(
            model=GROQ_MODEL,
            messages=[
                {"role": "system", "content": "Anda adalah AI trading kuantitatif spesialis SMC dan ICT. Anda WAJIB merespons HANYA dalam format JSON murni tanpa kalimat basa-basi."},
                {"role": "user", "content": prompt}
            ],
            temperature=0.2, # Menurunkan suhu untuk menajamkan perhitungan logika SMC/ICT
            response_format={"type": "json_object"},
            timeout=30 # Sedikit dinaikkan untuk mengakomodasi model 120B
        )
        result = json.loads(completion.choices[0].message.content)
        ok, why = validate_signal(result, price, defensive=(bias == "DEFENSIVE"))
        if not ok:
            return "SKIP"
        return result
    except:
        return None

def send_signal_ui(sig_data, target_chat):
    if not sig_data or sig_data == "SKIP": return
    symbol = sig_data.get('symbol')
    side = str(sig_data.get('signal', 'WAIT')).upper()
    entry, tp1, tp2, tp3, sl = sig_data.get('entry', 0), sig_data.get('tp1', 0), sig_data.get('tp2', 0), sig_data.get('tp3', 0), sig_data.get('sl', 0)
    if not symbol or side not in ['LONG', 'SHORT'] or entry == 0: return
    # Jaring pengaman kedua: jangan kirim sinyal yang gagal aturan risiko,
    # dari jalur mana pun fungsi ini dipanggil.
    ok, _why = validate_signal(sig_data)
    if not ok: return

    roi1, roi2, roi3 = calculate_roi(entry, tp1, side), calculate_roi(entry, tp2, side), calculate_roi(entry, tp3, side)
    side_label = "▲ BULLISH VECTOR" if side == "LONG" else "▼ BEARISH VECTOR"

    try:
        prob = int(float(sig_data.get('probability', 85)))
    except:
        prob = 85

    meter_fill = int(prob // 10)
    meter = "⬥" * meter_fill + "⬦" * (10 - meter_fill)
    tv_link = f"https://www.tradingview.com/chart/?symbol=BINANCE:{symbol}"

    msg = (
        f"╔══════════════════════╗\n"
        f"  **NEXUS QUANTUM TERMINAL**\n"
        f"╚══════════════════════╝\n\n"
        f"⬥ **IDENTIFIER:** `#{symbol}`\n"
        f"⬥ **EXECUTION:** `{side_label}`\n"
        f"⬥ **ALGORITHM:** `Neural-SMC v4.0 | AI-Quant Engine`\n"
        f"⬥ **STRENGTH:** `[{meter}] {prob}%` \n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"┌─── **ENTRY CORRIDOR** ───┐\n"
        f"   ` {format_price(entry)} `\n"
        f"└──────────────────────┘\n\n"
        f"⬥ **QUANTITATIVE TARGETS**\n"
        f"  ├─ **T1:** `{format_price(tp1)}` (`{roi1:+.1f}%`)\n"
        f"  ├─ **T2:** `{format_price(tp2)}` (`{roi2:+.1f}%`)\n"
        f"  └─ **T3:** `{format_price(tp3)}` (`{roi3:+.1f}%`)\n\n"
        f"⬥ **RISK MITIGATION (SL)**\n"
        f"  └─ `{format_price(sl)}` (Isolated {LEVERAGE}x)\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📝 **NEURAL REASONING:**\n"
        f"_{sig_data.get('reason', 'No data from model')}_\n\n"
        f"🔗 [ACCESS REAL-TIME DATA HUB]({tv_link})\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"**SMC GLOBAL • INSTITUTIONAL GRADE**"
    )
    bot.send_message(target_chat, msg, parse_mode="Markdown", disable_web_page_preview=False)
    if not any(s.get('symbol') == symbol for s in ACTIVE_SIGNALS):
        ACTIVE_SIGNALS.append(sig_data)
        save_state()

# --- MONITOR SIGNALS ---
def monitor_active_signals():
    global ACTIVE_SIGNALS, TRADE_HISTORY, COOLDOWN_COINS
    while True:
        try:
            for sig in ACTIVE_SIGNALS[:]:
                symbol, entry, side = sig['symbol'], float(sig['entry']), sig['signal'].upper()
                tp1, tp2, tp3, sl = float(sig['tp1']), float(sig['tp2']), float(sig['tp3']), float(sig['sl'])
                # Harga lewat layer (Binance, fallback BingX)
                res = get_price(symbol)
                if not res: continue
                curr, roi = float(res['price']), calculate_roi(entry, float(res['price']), side)

                is_finished, status = False, ""
                if (side == "LONG" and curr <= sl) or (side == "SHORT" and curr >= sl):
                    status, is_finished = "🛑 SL HIT", True
                elif (side == "LONG" and curr >= tp3) or (side == "SHORT" and curr <= tp3):
                    status, is_finished = "🎯 TP3 HIT", True
                else:
                    # Cek tiap level sendiri-sendiri (bukan elif): bila harga
                    # melompat melewati TP1+TP2 dalam satu poll 60 detik,
                    # kedua notifikasi tetap terkirim, bukan cuma TP2.
                    if (side == "LONG" and curr >= tp1) or (side == "SHORT" and curr <= tp1):
                        if not sig.get('tp1_n'):
                            bot.send_message(CHAT_ID, f"✅ **T1 CORRIDOR BREACHED**\nAsset: #{symbol}\nROI: {roi:+.1f}%"); sig['tp1_n'] = True
                    if (side == "LONG" and curr >= tp2) or (side == "SHORT" and curr <= tp2):
                        if not sig.get('tp2_n'):
                            bot.send_message(CHAT_ID, f"✅ **T2 CORRIDOR BREACHED**\nAsset: #{symbol}\nROI: {roi:+.1f}%"); sig['tp2_n'] = True
                    save_state()

                if is_finished:
                    bot.send_message(CHAT_ID, f"{status}\n#{symbol}\nROI: {roi:+.1f}%\nExit: {format_price(curr)}")
                    TRADE_HISTORY.append({"symbol": symbol, "roi": roi, "status": status, "timestamp": datetime.now(timezone.utc).isoformat()})
                    COOLDOWN_COINS[symbol] = datetime.now(timezone.utc) + timedelta(hours=4)
                    ACTIVE_SIGNALS.remove(sig)
                    save_state()
            time.sleep(60)
        except:
            time.sleep(60)

# --- DAILY REPORT ---
def daily_report_scheduler():
    global TRADE_HISTORY
    last_day = None
    while True:
        now = datetime.now(timezone.utc)
        # Kirim sekali per hari UTC, pada poll pertama setelah 00:00.
        # (Cek jam==0 dan menit==0 yang lama bisa kelewat bila proses
        # restart tepat di tengah malam, dan bisa dobel bila timing geser.)
        if now.hour == 0 and last_day != now.date():
            yesterday = now - timedelta(days=1)
            trades = [t for t in TRADE_HISTORY if datetime.fromisoformat(t['timestamp']) > yesterday]
            if trades:
                total_roi = sum([t['roi'] for t in trades])
                wr = (len([t for t in trades if t['roi'] > 0]) / len(trades)) * 100
                bot.send_message(CHAT_ID, f"📊 **NEXUS DAILY QUANT REPORT**\n━━━━━━━━━━━━━━\n✅ Vectors: {len(trades)}\n🏆 Accuracy: {wr:.1f}%\n💰 Total ROI: {total_roi:+.2f}%")
            last_day = now.date()
        time.sleep(60)

# --- RUN SCANNER ---
def run_scanner():
    global COOLDOWN_COINS
    # Ticker 24h lewat layer harga (Binance, fallback BingX)
    res = get_ticker_24hr_list()
    if not res: return
    now = datetime.now(timezone.utc)
    COOLDOWN_COINS = {k: v for k, v in COOLDOWN_COINS.items() if v > now}
    # LIKUIDITAS TETAP 10,000,000 SESUAI PERMINTAAN
    valid = [c for c in res if c['symbol'].endswith("USDT") and c['symbol'] not in STABLE_COINS and float(c['quoteVolume']) > 10000000]
    targets = sorted(valid, key=lambda x: float(x['priceChangePercent']), reverse=True)[:4] + sorted(valid, key=lambda x: float(x['priceChangePercent']))[:4] + sorted(valid, key=lambda x: float(x['quoteVolume']), reverse=True)[:2]
    for t in {v['symbol']: v for v in targets}.values():
        if any(s.get('symbol') == t['symbol'] for s in ACTIVE_SIGNALS) or t['symbol'] in COOLDOWN_COINS: continue
        sig = get_ai_analysis(t)
        if sig and sig != "SKIP":
            send_signal_ui(sig, CHAT_ID)
            time.sleep(15)

# --- TELEGRAM HANDLERS ---
@bot.message_handler(commands=['cek'])
@bot.message_handler(func=lambda m: m.text.lower().startswith('cek'))
def manual_check(message):
    if not is_authorized(message.from_user.id): return denied_access(message)
    try:
        parts = message.text.split()
        if len(parts) < 2: return
        coin = "".join(re.findall(r'[A-Z0-9]', parts[1].upper()))
        symbol = f"{coin}USDT"
        sent_msg = bot.send_message(message.chat.id, f"🔍 `QUANTUM_SCANNING:` **{symbol}**...")
        # Cek symbol di futures (Binance, fallback BingX)
        res = get_ticker_24hr(symbol)
        if res:
            sig = get_ai_analysis(res)
            bot.delete_message(message.chat.id, sent_msg.message_id)
            if sig == "SKIP" or not sig:
                bot.send_message(message.chat.id, f"⚠️ `INSUFFICIENT_DATA:` {symbol}")
            elif sig:
                send_signal_ui(sig, message.chat.id)
        else:
            bot.send_message(message.chat.id, f"❌ `IDENTIFIER_NOT_FOUND:` {symbol}")
    except:
        pass

@bot.message_handler(commands=['start'])
def start_cmd(message):
    if not is_authorized(message.from_user.id): return denied_access(message)
    markup = ReplyKeyboardMarkup(row_width=2, resize_keyboard=True)
    markup.add(KeyboardButton("🛰️ INITIATE SCAN"), KeyboardButton("🖥️ CORE STATUS"))
    bot.send_message(message.chat.id, "⚡ **NEXUS QUANTUM CORE ONLINE**", reply_markup=markup)

@bot.message_handler(func=lambda m: m.text == "🛰️ INITIATE SCAN")
def manual_scan(message):
    if not is_authorized(message.from_user.id): return denied_access(message)
    bot.reply_to(message, "🔄 `INITIATING_ASYNC_SCANNER...`")
    threading.Thread(target=run_scanner).start()

@bot.message_handler(func=lambda m: m.text == "🖥️ CORE STATUS")
def status_btn(message):
    if not is_authorized(message.from_user.id): return denied_access(message)
    bot.send_message(message.chat.id, f"🟢 **SYSTEM DIAGNOSTICS: OPTIMAL**\n🎯 Signals Monitored: {len(ACTIVE_SIGNALS)}")

if __name__ == "__main__":
    # Pulihkan sinyal aktif, riwayat, dan cooldown dari run sebelumnya
    load_state()

    # JALANKAN WEB SERVER UNTUK APLIKASI
    threading.Thread(target=lambda: app.run(host='0.0.0.0', port=PORT, use_reloader=False), daemon=True).start()
    
    # JALANKAN PROSES BACKROUND
    threading.Thread(target=monitor_active_signals, daemon=True).start()
    threading.Thread(target=daily_report_scheduler, daemon=True).start()

    def scheduler():
        while True:
            run_scanner()
            time.sleep(3700)

    threading.Thread(target=scheduler, daemon=True).start()
    bot.delete_webhook()
    bot.infinity_polling(skip_pending=True)
