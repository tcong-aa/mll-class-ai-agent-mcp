"""
Binance Price Monitor - Local FastAPI Server
实时获取 Binance K线数据并提供 Dashboard 可视化
"""
import asyncio
import logging
from datetime import datetime
from collections import deque
from contextlib import asynccontextmanager

import ccxt.pro as ccxtpro
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger('BinanceServer')

# Configuration
DEFAULT_SYMBOL = "BTC/USDT"
KLINE_TIMEFRAME = "5m"
MAX_KLINES = 288  # 1 day of 5min klines

# In-memory storage
klines_data: dict[str, deque] = {}  # symbol -> deque of klines
current_symbol = DEFAULT_SYMBOL
exchange = None
ws_task = None


class SymbolRequest(BaseModel):
    symbol: str  # e.g., "ETHUSDT" or "ETH/USDT"


def normalize_symbol(symbol: str) -> str:
    """Normalize symbol format to ccxt format (e.g., BTC/USDT)"""
    symbol = symbol.upper().strip()
    if "/" not in symbol:
        # Convert BTCUSDT -> BTC/USDT
        if symbol.endswith("USDT"):
            symbol = symbol[:-4] + "/USDT"
        elif symbol.endswith("BUSD"):
            symbol = symbol[:-4] + "/BUSD"
    return symbol


async def fetch_initial_klines(symbol: str, limit: int = MAX_KLINES):
    """Fetch initial historical klines for a symbol"""
    global exchange
    try:
        ohlcv = await exchange.fetch_ohlcv(symbol, KLINE_TIMEFRAME, limit=limit)
        if symbol not in klines_data:
            klines_data[symbol] = deque(maxlen=MAX_KLINES)
        klines_data[symbol].clear()
        for candle in ohlcv:
            klines_data[symbol].append({
                "timestamp": candle[0],
                "open": candle[1],
                "high": candle[2],
                "low": candle[3],
                "close": candle[4],
                "volume": candle[5]
            })
        logger.info(f"Fetched {len(ohlcv)} initial klines for {symbol}")
    except Exception as e:
        logger.error(f"Error fetching initial klines for {symbol}: {e}")


async def watch_klines():
    """Watch real-time klines via WebSocket"""
    global exchange, current_symbol
    while True:
        try:
            symbol = current_symbol
            ohlcv = await exchange.watch_ohlcv(symbol, KLINE_TIMEFRAME)
            if symbol not in klines_data:
                klines_data[symbol] = deque(maxlen=MAX_KLINES)
            
            for candle in ohlcv:
                kline = {
                    "timestamp": candle[0],
                    "open": candle[1],
                    "high": candle[2],
                    "low": candle[3],
                    "close": candle[4],
                    "volume": candle[5]
                }
                # Update or append kline
                if klines_data[symbol] and klines_data[symbol][-1]["timestamp"] == kline["timestamp"]:
                    klines_data[symbol][-1] = kline
                else:
                    klines_data[symbol].append(kline)
                    
        except Exception as e:
            logger.error(f"WebSocket error: {e}")
            await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler"""
    global exchange, ws_task
    
    # Startup
    logger.info("Starting Binance server...")
    exchange = ccxtpro.binance({"enableRateLimit": True})
    await fetch_initial_klines(current_symbol)
    ws_task = asyncio.create_task(watch_klines())
    logger.info(f"Server started, watching {current_symbol}")
    
    yield
    
    # Shutdown
    logger.info("Shutting down...")
    if ws_task:
        ws_task.cancel()
    if exchange:
        await exchange.close()


app = FastAPI(title="Binance Price Monitor", lifespan=lifespan)

# Mount static files for serving images
app.mount("/static", StaticFiles(directory="."), name="static")


@app.get("/api/price")
async def get_price():
    """Get current price for the active symbol"""
    symbol = current_symbol
    if symbol in klines_data and klines_data[symbol]:
        last_kline = klines_data[symbol][-1]
        return {
            "symbol": symbol,
            "price": last_kline["close"],
            "timestamp": last_kline["timestamp"],
            "time": datetime.fromtimestamp(last_kline["timestamp"] / 1000).isoformat()
        }
    return {"error": "No data available", "symbol": symbol}


@app.get("/api/klines")
async def get_klines(limit: int = 100):
    """Get klines for the active symbol"""
    symbol = current_symbol
    if symbol in klines_data:
        data = list(klines_data[symbol])[-limit:]
        return {"symbol": symbol, "klines": data, "count": len(data)}
    return {"symbol": symbol, "klines": [], "count": 0}


@app.get("/api/history/{symbol}")
async def get_history(symbol: str, limit: int = 100):
    """Get price history for any symbol"""
    symbol = normalize_symbol(symbol)
    try:
        ohlcv = await exchange.fetch_ohlcv(symbol, KLINE_TIMEFRAME, limit=limit)
        klines = [
            {
                "timestamp": c[0],
                "open": c[1],
                "high": c[2],
                "low": c[3],
                "close": c[4],
                "volume": c[5]
            }
            for c in ohlcv
        ]
        return {"symbol": symbol, "klines": klines, "count": len(klines)}
    except Exception as e:
        return {"error": str(e), "symbol": symbol}


@app.post("/api/symbol")
async def set_symbol(req: SymbolRequest):
    """Switch the monitored symbol"""
    global current_symbol
    new_symbol = normalize_symbol(req.symbol)
    old_symbol = current_symbol
    current_symbol = new_symbol
    
    # Fetch initial data for new symbol if not cached
    if new_symbol not in klines_data or len(klines_data[new_symbol]) < MAX_KLINES:
        await fetch_initial_klines(new_symbol, limit=MAX_KLINES)
    
    logger.info(f"Switched symbol from {old_symbol} to {new_symbol}")
    return {"success": True, "old_symbol": old_symbol, "new_symbol": new_symbol}


@app.get("/api/status")
async def get_status():
    """Get server status"""
    return {
        "current_symbol": current_symbol,
        "cached_symbols": list(klines_data.keys()),
        "klines_count": {s: len(d) for s, d in klines_data.items()}
    }


def calculate_sma(closes: list, period: int) -> float | None:
    """Calculate Simple Moving Average"""
    if len(closes) < period:
        return None
    return sum(closes[-period:]) / period


def calculate_rsi(closes: list, period: int = 14) -> float | None:
    """Calculate Relative Strength Index"""
    if len(closes) < period + 1:
        return None
    
    gains = []
    losses = []
    for i in range(-period, 0):
        change = closes[i] - closes[i - 1]
        if change > 0:
            gains.append(change)
            losses.append(0)
        else:
            gains.append(0)
            losses.append(abs(change))
    
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    
    if avg_loss == 0:
        return 100.0
    
    rs = avg_gain / avg_loss
    rsi = 100 - (100 / (1 + rs))
    return round(rsi, 2)


def calculate_bollinger_bands(closes: list, period: int = 20, std_dev: float = 2.0) -> dict | None:
    """Calculate Bollinger Bands"""
    if len(closes) < period:
        return None
    
    sma = sum(closes[-period:]) / period
    variance = sum((x - sma) ** 2 for x in closes[-period:]) / period
    std = variance ** 0.5
    
    return {
        "upper": round(sma + std_dev * std, 2),
        "middle": round(sma, 2),
        "lower": round(sma - std_dev * std, 2)
    }


def calculate_volume_ratio(volumes: list, period: int = 20) -> float | None:
    """Calculate volume ratio vs average"""
    if len(volumes) < period + 1:
        return None
    avg_volume = sum(volumes[-period-1:-1]) / period
    if avg_volume == 0:
        return None
    return round(volumes[-1] / avg_volume, 2)


@app.get("/api/analyze/{symbol}")
async def analyze_trend(symbol: str):
    """Analyze technical indicators for a symbol"""
    symbol = normalize_symbol(symbol)
    
    try:
        # Fetch 100 klines for analysis
        ohlcv = await exchange.fetch_ohlcv(symbol, KLINE_TIMEFRAME, limit=100)
        
        if len(ohlcv) < 20:
            return {"error": "Not enough data for analysis", "symbol": symbol}
        
        closes = [c[4] for c in ohlcv]
        volumes = [c[5] for c in ohlcv]
        
        current_price = closes[-1]
        prev_price = closes[-2] if len(closes) > 1 else current_price
        price_change = round((current_price - prev_price) / prev_price * 100, 2)
        
        # Calculate indicators
        sma5 = calculate_sma(closes, 5)
        sma20 = calculate_sma(closes, 20)
        sma60 = calculate_sma(closes, 60)
        rsi = calculate_rsi(closes, 14)
        bollinger = calculate_bollinger_bands(closes, 20, 2.0)
        volume_ratio = calculate_volume_ratio(volumes, 20)
        
        # Generate signals
        signals = []
        trend = "震荡"
        
        # MA signals
        if sma5 and sma20:
            if current_price > sma20 and sma5 > sma20:
                signals.append("均线多头排列")
                trend = "多头"
            elif current_price < sma20 and sma5 < sma20:
                signals.append("均线空头排列")
                trend = "空头"
            
            # Golden/Death cross detection (compare last 2 periods)
            if len(closes) >= 21:
                prev_sma5 = calculate_sma(closes[:-1], 5)
                prev_sma20 = calculate_sma(closes[:-1], 20)
                if prev_sma5 and prev_sma20:
                    if prev_sma5 < prev_sma20 and sma5 > sma20:
                        signals.append("金叉形成")
                    elif prev_sma5 > prev_sma20 and sma5 < sma20:
                        signals.append("死叉形成")
        
        # RSI signals
        rsi_status = "中性"
        if rsi:
            if rsi > 70:
                signals.append("RSI超买")
                rsi_status = "超买"
            elif rsi < 30:
                signals.append("RSI超卖")
                rsi_status = "超卖"
        
        # Bollinger signals
        bb_position = "中轨附近"
        if bollinger:
            if current_price >= bollinger["upper"]:
                signals.append("触及布林上轨")
                bb_position = "上轨压力"
            elif current_price <= bollinger["lower"]:
                signals.append("触及布林下轨")
                bb_position = "下轨支撑"
        
        # Volume signals
        volume_status = "正常"
        if volume_ratio:
            if volume_ratio > 2:
                if price_change > 0:
                    signals.append("放量上涨")
                    volume_status = "放量"
                else:
                    signals.append("放量下跌")
                    volume_status = "放量"
            elif volume_ratio < 0.5:
                signals.append("成交萎缩")
                volume_status = "缩量"
        
        # Generate recommendation
        if trend == "多头" and rsi_status != "超买":
            recommendation = "趋势向上，可考虑逢低做多"
            if signals and "金叉形成" in signals:
                recommendation = "金叉确认，可考虑买入"
        elif trend == "空头" and rsi_status != "超卖":
            recommendation = "趋势向下，建议观望或轻仓做空"
            if signals and "死叉形成" in signals:
                recommendation = "死叉确认，建议离场观望"
        elif rsi_status == "超买":
            recommendation = "超买区域，注意回调风险，不建议追高"
        elif rsi_status == "超卖":
            recommendation = "超卖区域，可能反弹，可轻仓试多"
        else:
            recommendation = "震荡区间，建议观望等待方向明确"
        
        return {
            "symbol": symbol,
            "current_price": current_price,
            "price_change_percent": price_change,
            "indicators": {
                "sma5": round(sma5, 2) if sma5 else None,
                "sma20": round(sma20, 2) if sma20 else None,
                "sma60": round(sma60, 2) if sma60 else None,
                "rsi": rsi,
                "rsi_status": rsi_status,
                "bollinger": bollinger,
                "bollinger_position": bb_position,
                "volume_ratio": volume_ratio,
                "volume_status": volume_status
            },
            "trend": trend,
            "signals": signals,
            "recommendation": recommendation
        }
        
    except Exception as e:
        logger.error(f"Error analyzing {symbol}: {e}")
        return {"error": str(e), "symbol": symbol}


@app.get("/", response_class=HTMLResponse)
async def dashboard():
    """Render K-line dashboard"""
    return f"""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Binance K-Line Dashboard</title>
    <script src="https://cdn.jsdelivr.net/npm/lightweight-charts@4.1.0/dist/lightweight-charts.standalone.production.js"></script>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{
            font-family: 'Segoe UI', system-ui, sans-serif;
            background: linear-gradient(135deg, #1a1a2e 0%, #16213e 50%, #0f3460 100%);
            min-height: 100vh;
            color: #e8e8e8;
        }}
        .container {{
            max-width: 1400px;
            margin: 0 auto;
            padding: 20px;
        }}
        header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 20px;
            padding: 20px 30px;
            background: rgba(255,255,255,0.05);
            border-radius: 16px;
            backdrop-filter: blur(10px);
            border: 1px solid rgba(255,255,255,0.1);
        }}
        .logo {{
            font-size: 1.8em;
            font-weight: 700;
            background: linear-gradient(90deg, #00d9ff, #00ff88);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }}
        .price-info {{
            text-align: right;
        }}
        .current-price {{
            font-size: 2.5em;
            font-weight: 700;
            color: #00ff88;
        }}
        .price-change {{
            font-size: 1.1em;
            margin-top: 4px;
        }}
        .price-change.up {{ color: #26a69a; }}
        .price-change.down {{ color: #ef5350; }}
        .symbol-badge {{
            display: inline-block;
            padding: 6px 16px;
            background: linear-gradient(90deg, #00d9ff33, #00ff8833);
            border-radius: 20px;
            font-size: 0.9em;
            margin-bottom: 8px;
        }}
        #chart {{
            width: 100%;
            height: 450px;
            background: rgba(0,0,0,0.3);
            border-radius: 16px;
            overflow: hidden;
            border: 1px solid rgba(255,255,255,0.1);
        }}
        .indicators-panel {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 16px;
            margin-top: 20px;
        }}
        .indicator-card {{
            background: rgba(255,255,255,0.05);
            border-radius: 12px;
            padding: 16px;
            border: 1px solid rgba(255,255,255,0.1);
        }}
        .indicator-card h3 {{
            font-size: 0.85em;
            color: #888;
            margin-bottom: 8px;
            text-transform: uppercase;
            letter-spacing: 1px;
        }}
        .indicator-value {{
            font-size: 1.5em;
            font-weight: 700;
        }}
        .indicator-status {{
            font-size: 0.9em;
            margin-top: 4px;
            padding: 4px 10px;
            border-radius: 8px;
            display: inline-block;
        }}
        .status-bullish {{ background: rgba(38, 166, 154, 0.3); color: #26a69a; }}
        .status-bearish {{ background: rgba(239, 83, 80, 0.3); color: #ef5350; }}
        .status-neutral {{ background: rgba(255, 193, 7, 0.3); color: #ffc107; }}
        .trend-badge {{
            font-size: 1.2em;
            padding: 8px 20px;
            border-radius: 12px;
            font-weight: 700;
        }}
        .trend-bullish {{ background: linear-gradient(90deg, #26a69a, #2ecc71); color: #fff; }}
        .trend-bearish {{ background: linear-gradient(90deg, #ef5350, #e74c3c); color: #fff; }}
        .trend-neutral {{ background: linear-gradient(90deg, #ffc107, #f39c12); color: #000; }}
        .signals-list {{
            display: flex;
            flex-wrap: wrap;
            gap: 8px;
            margin-top: 8px;
        }}
        .signal-tag {{
            padding: 4px 12px;
            background: rgba(0, 217, 255, 0.2);
            border-radius: 16px;
            font-size: 0.85em;
            border: 1px solid rgba(0, 217, 255, 0.3);
        }}
        .recommendation {{
            background: rgba(255,255,255,0.08);
            border-radius: 12px;
            padding: 16px;
            margin-top: 16px;
            border-left: 4px solid #00d9ff;
        }}
        .recommendation h3 {{
            color: #00d9ff;
            margin-bottom: 8px;
        }}
        .controls {{
            display: flex;
            gap: 12px;
            margin-top: 20px;
            flex-wrap: wrap;
        }}
        .symbol-btn {{
            padding: 12px 24px;
            border: none;
            border-radius: 12px;
            cursor: pointer;
            font-size: 1em;
            font-weight: 600;
            transition: all 0.3s ease;
            background: rgba(255,255,255,0.1);
            color: #fff;
            border: 1px solid rgba(255,255,255,0.2);
        }}
        .symbol-btn:hover {{
            background: rgba(0,217,255,0.3);
            transform: translateY(-2px);
        }}
        .symbol-btn.active {{
            background: linear-gradient(90deg, #00d9ff, #00ff88);
            color: #000;
        }}
        .update-time {{
            font-size: 0.85em;
            color: #888;
        }}
        .ma-legend {{
            display: flex;
            gap: 16px;
            margin-top: 8px;
            font-size: 0.85em;
        }}
        .ma-legend span {{
            display: flex;
            align-items: center;
            gap: 6px;
        }}
        .ma-dot {{
            width: 10px;
            height: 10px;
            border-radius: 50%;
        }}
        .ma5-color {{ background: #f59e0b; }}
        .ma20-color {{ background: #3b82f6; }}
        .ma60-color {{ background: #8b5cf6; }}
        .bollinger-info {{
            font-size: 0.9em;
            color: #aaa;
            margin-top: 4px;
        }}
        .header-img {{
            width: 120px;
            height: 120px;
            border-radius: 16px;
            object-fit: cover;
        }}
        .logo-section {{
            display: flex;
            align-items: center;
            gap: 12px;
        }}
    </style>
</head>
<body>
    <div class="container">
        <header>
            <div class="logo-section">
                <img src="/static/aa.gif" alt="Livermore" class="header-img">
                <div>
                    <div class="logo">Binance Live</div>
                    <div class="update-time">Last update: <span id="updateTime">-</span></div>
                    <div class="ma-legend">
                        <span><div class="ma-dot ma5-color"></div> SMA5</span>
                        <span><div class="ma-dot ma20-color"></div> SMA20</span>
                        <span><div class="ma-dot ma60-color"></div> SMA60</span>
                    </div>
                </div>
            </div>
            <div class="price-info">
                <div class="symbol-badge" id="symbolBadge">{current_symbol}</div>
                <div class="current-price" id="currentPrice">-</div>
                <div class="price-change" id="priceChange">-</div>
            </div>
        </header>
        
        <div id="chart"></div>
        
        <div class="indicators-panel">
            <div class="indicator-card">
                <h3>📈 趋势</h3>
                <div id="trendBadge" class="trend-badge trend-neutral">加载中...</div>
            </div>
            <div class="indicator-card">
                <h3>📊 RSI (14)</h3>
                <div class="indicator-value" id="rsiValue">-</div>
                <div class="indicator-status status-neutral" id="rsiStatus">-</div>
            </div>
            <div class="indicator-card">
                <h3>📉 布林带</h3>
                <div class="indicator-value" id="bbPosition">-</div>
                <div class="bollinger-info" id="bbInfo">-</div>
            </div>
            <div class="indicator-card">
                <h3>📦 成交量</h3>
                <div class="indicator-value" id="volumeRatio">-</div>
                <div class="indicator-status status-neutral" id="volumeStatus">-</div>
            </div>
            <div class="indicator-card" style="grid-column: span 2;">
                <h3>🚦 信号</h3>
                <div class="signals-list" id="signalsList">-</div>
            </div>
        </div>
        
        <div class="recommendation" id="recommendation">
            <h3>💡 操作建议</h3>
            <div id="recommendationText">加载中...</div>
        </div>
        
        <div class="controls">
            <button class="symbol-btn" onclick="switchSymbol('BTCUSDT')">BTC</button>
            <button class="symbol-btn" onclick="switchSymbol('ETHUSDT')">ETH</button>
            <button class="symbol-btn" onclick="switchSymbol('BNBUSDT')">BNB</button>
            <button class="symbol-btn" onclick="switchSymbol('SOLUSDT')">SOL</button>
            <button class="symbol-btn" onclick="switchSymbol('XRPUSDT')">XRP</button>
        </div>
    </div>

    <script>
        const chart = LightweightCharts.createChart(document.getElementById('chart'), {{
            layout: {{
                background: {{ type: 'solid', color: 'transparent' }},
                textColor: '#d1d4dc',
            }},
            grid: {{
                vertLines: {{ color: 'rgba(42, 46, 57, 0.5)' }},
                horzLines: {{ color: 'rgba(42, 46, 57, 0.5)' }},
            }},
            crosshair: {{
                mode: LightweightCharts.CrosshairMode.Normal,
            }},
            timeScale: {{
                timeVisible: true,
                secondsVisible: false,
            }},
        }});

        const candleSeries = chart.addCandlestickSeries({{
            upColor: '#26a69a',
            downColor: '#ef5350',
            borderVisible: false,
            wickUpColor: '#26a69a',
            wickDownColor: '#ef5350',
        }});
        
        // Add MA lines
        const sma5Series = chart.addLineSeries({{ color: '#f59e0b', lineWidth: 1, priceLineVisible: false }});
        const sma20Series = chart.addLineSeries({{ color: '#3b82f6', lineWidth: 1, priceLineVisible: false }});
        const sma60Series = chart.addLineSeries({{ color: '#8b5cf6', lineWidth: 1, priceLineVisible: false }});
        
        // Bollinger Bands
        const bbUpperSeries = chart.addLineSeries({{ color: 'rgba(156, 163, 175, 0.5)', lineWidth: 1, lineStyle: 2, priceLineVisible: false }});
        const bbLowerSeries = chart.addLineSeries({{ color: 'rgba(156, 163, 175, 0.5)', lineWidth: 1, lineStyle: 2, priceLineVisible: false }});

        function calculateSMA(data, period) {{
            const result = [];
            for (let i = period - 1; i < data.length; i++) {{
                let sum = 0;
                for (let j = 0; j < period; j++) {{
                    sum += data[i - j].close;
                }}
                result.push({{ time: data[i].time, value: sum / period }});
            }}
            return result;
        }}
        
        function calculateBollingerBands(data, period = 20, stdDev = 2) {{
            const upper = [], lower = [];
            for (let i = period - 1; i < data.length; i++) {{
                let sum = 0;
                for (let j = 0; j < period; j++) sum += data[i - j].close;
                const sma = sum / period;
                let variance = 0;
                for (let j = 0; j < period; j++) variance += Math.pow(data[i - j].close - sma, 2);
                const std = Math.sqrt(variance / period);
                upper.push({{ time: data[i].time, value: sma + stdDev * std }});
                lower.push({{ time: data[i].time, value: sma - stdDev * std }});
            }}
            return {{ upper, lower }};
        }}

        let currentSymbolName = '{current_symbol}';
        
        async function fetchAndRender() {{
            try {{
                const res = await fetch('/api/klines?limit=288');
                const data = await res.json();
                
                if (data.klines && data.klines.length > 0) {{
                    const chartData = data.klines.map(k => ({{
                        time: k.timestamp / 1000,
                        open: k.open,
                        high: k.high,
                        low: k.low,
                        close: k.close
                    }}));
                    candleSeries.setData(chartData);
                    
                    // Calculate and render MAs
                    sma5Series.setData(calculateSMA(chartData, 5));
                    sma20Series.setData(calculateSMA(chartData, 20));
                    if (chartData.length >= 60) {{
                        sma60Series.setData(calculateSMA(chartData, 60));
                    }}
                    
                    // Bollinger Bands
                    const bb = calculateBollingerBands(chartData, 20, 2);
                    bbUpperSeries.setData(bb.upper);
                    bbLowerSeries.setData(bb.lower);
                    
                    const last = data.klines[data.klines.length - 1];
                    const prev = data.klines.length > 1 ? data.klines[data.klines.length - 2] : last;
                    const change = ((last.close - prev.close) / prev.close * 100).toFixed(2);
                    
                    document.getElementById('currentPrice').textContent = 
                        '$' + parseFloat(last.close).toLocaleString(undefined, {{minimumFractionDigits: 2, maximumFractionDigits: 2}});
                    document.getElementById('symbolBadge').textContent = data.symbol;
                    document.getElementById('updateTime').textContent = new Date().toLocaleTimeString();
                    
                    const priceChangeEl = document.getElementById('priceChange');
                    priceChangeEl.textContent = (change >= 0 ? '+' : '') + change + '%';
                    priceChangeEl.className = 'price-change ' + (change >= 0 ? 'up' : 'down');
                    
                    document.querySelectorAll('.symbol-btn').forEach(btn => {{
                        btn.classList.toggle('active', data.symbol.includes(btn.textContent));
                    }});
                    
                    currentSymbolName = data.symbol;
                }}
                
                // Fetch analysis data
                await fetchAnalysis();
                
            }} catch (e) {{
                console.error('Fetch error:', e);
            }}
        }}
        
        async function fetchAnalysis() {{
            try {{
                const symbolCode = currentSymbolName.replace('/', '');
                const res = await fetch('/api/analyze/' + symbolCode);
                const data = await res.json();
                
                if (data.error) return;
                
                // Update trend badge
                const trendEl = document.getElementById('trendBadge');
                trendEl.textContent = data.trend;
                trendEl.className = 'trend-badge ' + (
                    data.trend === '多头' ? 'trend-bullish' : 
                    data.trend === '空头' ? 'trend-bearish' : 'trend-neutral'
                );
                
                // Update RSI
                document.getElementById('rsiValue').textContent = data.indicators.rsi || '-';
                const rsiStatusEl = document.getElementById('rsiStatus');
                rsiStatusEl.textContent = data.indicators.rsi_status;
                rsiStatusEl.className = 'indicator-status ' + (
                    data.indicators.rsi_status === '超买' ? 'status-bearish' :
                    data.indicators.rsi_status === '超卖' ? 'status-bullish' : 'status-neutral'
                );
                
                // Update Bollinger
                document.getElementById('bbPosition').textContent = data.indicators.bollinger_position;
                if (data.indicators.bollinger) {{
                    document.getElementById('bbInfo').textContent = 
                        '上轨: $' + data.indicators.bollinger.upper.toLocaleString() + 
                        ' | 下轨: $' + data.indicators.bollinger.lower.toLocaleString();
                }}
                
                // Update Volume
                document.getElementById('volumeRatio').textContent = data.indicators.volume_ratio ? data.indicators.volume_ratio + 'x' : '-';
                const volStatusEl = document.getElementById('volumeStatus');
                volStatusEl.textContent = data.indicators.volume_status;
                volStatusEl.className = 'indicator-status ' + (
                    data.indicators.volume_status === '放量' ? 'status-bullish' :
                    data.indicators.volume_status === '缩量' ? 'status-bearish' : 'status-neutral'
                );
                
                // Update signals
                const signalsEl = document.getElementById('signalsList');
                if (data.signals && data.signals.length > 0) {{
                    signalsEl.innerHTML = data.signals.map(s => '<span class="signal-tag">' + s + '</span>').join('');
                }} else {{
                    signalsEl.innerHTML = '<span class="signal-tag">无明显信号</span>';
                }}
                
                // Update recommendation
                document.getElementById('recommendationText').textContent = data.recommendation;
                
            }} catch (e) {{
                console.error('Analysis error:', e);
            }}
        }}

        async function switchSymbol(symbol) {{
            try {{
                await fetch('/api/symbol', {{
                    method: 'POST',
                    headers: {{ 'Content-Type': 'application/json' }},
                    body: JSON.stringify({{ symbol }})
                }});
                await fetchAndRender();
            }} catch (e) {{
                console.error('Switch error:', e);
            }}
        }}

        // Initial load and auto-refresh every 2 seconds
        fetchAndRender();
        setInterval(fetchAndRender, 2000);
        
        // Responsive chart
        window.addEventListener('resize', () => {{
            chart.applyOptions({{ width: document.getElementById('chart').clientWidth }});
        }});
    </script>
</body>
</html>
"""


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
