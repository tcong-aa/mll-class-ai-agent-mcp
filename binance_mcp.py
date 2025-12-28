"""
Binance MCP Tool - 提供加密货币价格查询功能
可通过 MCP 协议被远程 AI 调用
"""
from fastmcp import FastMCP
import httpx
import logging

logger = logging.getLogger('BinanceMCP')

# Local server URL
LOCAL_SERVER = "http://localhost:8080"

# Create MCP server
mcp = FastMCP("BinanceCrypto")


@mcp.tool()
async def get_crypto_price(symbol: str = "BTC") -> dict:
    """
    获取指定加密货币的实时价格。
    
    Args:
        symbol: 加密货币符号，如 BTC, ETH, SOL 等，默认为 BTC
    
    Returns:
        包含当前价格、时间戳等信息的字典
    """
    try:
        async with httpx.AsyncClient() as client:
            # First set the symbol
            await client.post(
                f"{LOCAL_SERVER}/api/symbol",
                json={"symbol": f"{symbol.upper()}USDT"}
            )
            # Then get the price
            resp = await client.get(f"{LOCAL_SERVER}/api/price")
            data = resp.json()
            
            if "error" in data:
                return {"success": False, "error": data["error"]}
            
            return {
                "success": True,
                "symbol": data.get("symbol"),
                "price": data.get("price"),
                "time": data.get("time")
            }
    except Exception as e:
        logger.error(f"Error getting price: {e}")
        return {"success": False, "error": str(e)}


@mcp.tool()
async def get_price_history(symbol: str = "BTC", limit: int = 100) -> dict:
    """
    获取指定加密货币的价格历史（K线数据）。
    
    Args:
        symbol: 加密货币符号，如 BTC, ETH, SOL 等，默认为 BTC
        limit: 返回的K线数量，默认100条，最大288条（1天的5分钟K线）
    
    Returns:
        包含K线数据的JSON，每条包含 timestamp, open, high, low, close, volume
    """
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                f"{LOCAL_SERVER}/api/history/{symbol.upper()}USDT",
                params={"limit": min(limit, 288)}
            )
            data = resp.json()
            
            if "error" in data:
                return {"success": False, "error": data["error"]}
            
            return {
                "success": True,
                "symbol": data.get("symbol"),
                "count": data.get("count"),
                "klines": data.get("klines", [])
            }
    except Exception as e:
        logger.error(f"Error getting history: {e}")
        return {"success": False, "error": str(e)}


@mcp.tool()
async def switch_dashboard_symbol(symbol: str) -> dict:
    """
    切换 Dashboard 显示的加密货币。调用后 Dashboard 将实时显示新的币种K线图。
    
    Args:
        symbol: 加密货币符号，如 BTC, ETH, SOL, BNB, XRP 等
    
    Returns:
        切换结果，包含旧符号和新符号
    """
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"{LOCAL_SERVER}/api/symbol",
                json={"symbol": f"{symbol.upper()}USDT"}
            )
            data = resp.json()
            
            if data.get("success"):
                return {
                    "success": True,
                    "message": f"Dashboard 已切换到 {data.get('new_symbol')}",
                    "old_symbol": data.get("old_symbol"),
                    "new_symbol": data.get("new_symbol")
                }
            return {"success": False, "error": "Switch failed"}
    except Exception as e:
        logger.error(f"Error switching symbol: {e}")
        return {"success": False, "error": str(e)}


@mcp.tool()
async def analyze_trend(symbol: str = "BTC") -> dict:
    """
    分析指定加密货币的技术指标并给出交易建议。
    
    自动计算以下指标：
    - SMA5, SMA20, SMA60 均线
    - RSI(14) 相对强弱指标
    - 布林带上中下轨
    - 成交量分析
    
    并根据指标综合判断趋势方向和交易建议。
    
    Args:
        symbol: 加密货币符号，如 BTC, ETH, SOL 等，默认为 BTC
    
    Returns:
        包含技术指标、趋势判断、交易信号和操作建议的完整分析报告
    """
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                f"{LOCAL_SERVER}/api/analyze/{symbol.upper()}USDT"
            )
            data = resp.json()
            
            if "error" in data:
                return {"success": False, "error": data["error"]}
            
            return {
                "success": True,
                **data
            }
    except Exception as e:
        logger.error(f"Error analyzing trend: {e}")
        return {"success": False, "error": str(e)}


if __name__ == "__main__":
    mcp.run(transport="stdio")
