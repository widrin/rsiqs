import { createServer } from "node:http";
import { URL } from "node:url";
import { stocks } from "stock-api";

const port = Number(process.env.PORT || 8765);
const ttlMs = Number(process.env.STOCK_API_CACHE_TTL_MS || 60_000);
const cache = new Map();

function stockCode(code) {
  const value = String(code).trim().toUpperCase();
  if (/^(SH|SZ|BJ)\d{6}$/.test(value)) return value;
  if (/^6\d{5}$/.test(value)) return `SH${value}`;
  if (/^[03]\d{5}$/.test(value)) return `SZ${value}`;
  return `BJ${value}`;
}

function send(response, status, body) {
  response.writeHead(status, { "content-type": "application/json; charset=utf-8" });
  response.end(JSON.stringify(body));
}

async function cached(key, loader) {
  const hit = cache.get(key);
  if (hit && hit.expires > Date.now()) return hit.value;
  const value = await loader();
  cache.set(key, { value, expires: Date.now() + ttlMs });
  return value;
}

async function route(request, response) {
  const url = new URL(request.url, `http://${request.headers.host}`);
  if (url.pathname === "/health") {
    send(response, 200, { status: "ok", sources: stocks.getSources(), cache_ttl_ms: ttlMs });
    return;
  }
  if (url.pathname === "/stock") {
    const codes = (url.searchParams.get("codes") || "").split(",").filter(Boolean).map(stockCode);
    if (!codes.length || codes.length > 200) return send(response, 400, { error: "codes must contain 1..200 symbols" });
    const result = await cached(`stock:${codes.join(",")}`, () => stocks.auto.getStocks(codes));
    send(response, 200, { stocks: result });
    return;
  }
  if (url.pathname === "/kline") {
    const code = stockCode(url.searchParams.get("code") || "");
    if (!/^((SH)|(SZ)|(BJ))\d{6}$/.test(code)) return send(response, 400, { error: "invalid code" });
    const period = url.searchParams.get("period") || "day";
    const count = Math.min(Number(url.searchParams.get("count") || 120), 5000);
    const adjust = url.searchParams.get("adjust") || "none";
    const result = await cached(`kline:${code}:${period}:${count}:${adjust}`, () =>
      stocks.auto.getKlines(code, { period, count, adjust }));
    send(response, 200, { code, source: result.find(row => row.source)?.source || "auto", klines: result });
    return;
  }
  if (url.pathname === "/inspect") {
    const code = stockCode(url.searchParams.get("code") || "");
    if (!/^((SH)|(SZ)|(BJ))\d{6}$/.test(code)) return send(response, 400, { error: "invalid code" });
    send(response, 200, await stocks.auto.inspectStock(code));
    return;
  }
  send(response, 404, { error: "not found" });
}

createServer((request, response) => {
  route(request, response).catch(error => send(response, 502, {
    error: error instanceof Error ? error.message : String(error)
  }));
}).listen(port, "127.0.0.1", () => {
  console.log(`stock-api sidecar listening on http://127.0.0.1:${port}`);
});
